import socket
from datetime import datetime, timedelta
from http import HTTPStatus

import requests
from sqlalchemy import and_, or_, select

from config.database import database
from config.logger import Logger
from config.settings import settings
from enums.notification_status import NotificationStatus
from models.notification import Notification
from services.evolution_status_service import EvolutionStatusRepository
from services.whatsapp_service import WhatsappService


class NotificationService:
    __EVOLUTION_STATUS_MAP = {
        'PENDING': NotificationStatus.PENDING,
        'SERVER_ACK': NotificationStatus.SERVER_ACK,
        'DELIVERY_ACK': NotificationStatus.DELIVERED,
        'DELIVERED': NotificationStatus.DELIVERED,
        'READ': NotificationStatus.DELIVERED,
        'PLAYED': NotificationStatus.DELIVERED,
        'ERROR': NotificationStatus.ERROR,
        'FAILED': NotificationStatus.ERROR,
    }

    def __init__(
        self,
        whatsapp_service=None,
        status_repository=None,
        now=None,
    ):
        self.__whatsapp_service = whatsapp_service or WhatsappService()
        self.__status_repository = status_repository or EvolutionStatusRepository()
        self.__logger = Logger(__name__)
        self.__now = now or datetime.now
        self.__max_attempts = settings.NOTIFICATION_MAX_ATTEMPTS
        self.__backoff_base = settings.NOTIFICATION_BACKOFF_BASE_SECONDS
        self.__backoff_max = settings.NOTIFICATION_BACKOFF_MAX_SECONDS
        self.__batch_size = settings.NOTIFICATION_BATCH_SIZE
        self.__max_age_hours = settings.NOTIFICATION_MAX_AGE_HOURS
        self.__unknown_grace = settings.NOTIFICATION_UNKNOWN_GRACE_SECONDS
        self.__pending_stale = settings.NOTIFICATION_PENDING_STALE_SECONDS
        self.__reconciliation_grace = settings.NOTIFICATION_RECONCILIATION_GRACE_SECONDS

    def dispatch(self) -> int:
        """Send every notification that is ready for a delivery attempt."""
        now = self.__now()
        cutoff = self.__max_age_cutoff(now)
        processed = 0

        with database.session_scope() as session:
            statement = (
                select(Notification)
                .where(
                    Notification.created_at >= cutoff,
                    Notification.attempts < self.__max_attempts,
                    or_(
                        and_(
                            Notification.status == NotificationStatus.QUEUED,
                            or_(
                                Notification.next_attempt_at.is_(None),
                                Notification.next_attempt_at <= now,
                            ),
                        ),
                        and_(
                            Notification.status == NotificationStatus.ERROR,
                            or_(
                                Notification.next_attempt_at.is_(None),
                                Notification.next_attempt_at <= now,
                            ),
                        ),
                    ),
                )
                .order_by(Notification.id)
                .limit(self.__batch_size)
            )
            if session.get_bind().dialect.name == 'postgresql':
                statement = statement.with_for_update(skip_locked=True)

            notifications = session.scalars(statement).all()
            for notification in notifications:
                self.__dispatch_one(notification, now)
                session.commit()
                processed += 1

        return processed

    def reconcile(self) -> int:
        """Refresh delivery statuses and recover uncertain deliveries."""
        now = self.__now()
        cutoff = self.__max_age_cutoff(now)
        processed = self.__expire_old_queued_and_error(now, cutoff)

        with database.session_scope() as session:
            statement = (
                select(Notification)
                .where(
                    or_(
                        Notification.status.in_([
                            NotificationStatus.PENDING,
                            NotificationStatus.SERVER_ACK,
                        ]),
                        and_(
                            Notification.status == NotificationStatus.UNKNOWN,
                            or_(
                                Notification.next_attempt_at.is_(None),
                                Notification.next_attempt_at <= now,
                            ),
                        ),
                    )
                )
                .order_by(Notification.id)
                .limit(self.__batch_size)
            )
            if session.get_bind().dialect.name == 'postgresql':
                statement = statement.with_for_update(skip_locked=True)

            notifications = session.scalars(statement).all()
            for notification in notifications:
                self.__reconcile_one(notification, now)
                session.commit()
                processed += 1

        return processed

    def __expire_old_queued_and_error(self, now, cutoff):
        with database.session_scope() as session:
            statement = (
                select(Notification)
                .where(
                    Notification.created_at < cutoff,
                    Notification.max_age_alerted_at.is_(None),
                    or_(
                        Notification.status == NotificationStatus.QUEUED,
                        and_(
                            Notification.status == NotificationStatus.ERROR,
                            Notification.attempts < self.__max_attempts,
                        ),
                    ),
                )
                .order_by(Notification.id)
                .limit(self.__batch_size)
            )
            notifications = session.scalars(statement).all()
            for notification in notifications:
                notification.status = NotificationStatus.ERROR
                notification.next_attempt_at = None
                notification.last_error = self.__max_age_error_message(notification)
                self.__alert_max_age(notification, now)
        return len(notifications)

    def __dispatch_one(self, notification, now):
        notification.attempts += 1
        notification.last_attempt_at = now
        # A new attempt has no message id until Evolution accepts it. Never
        # reconcile an uncertain outcome against an id from a previous attempt.
        notification.message_id = None

        try:
            data = self.__whatsapp_service.send_message(
                notification.recipient,
                notification.message,
            )
        except requests.ConnectTimeout as exc:
            self.__mark_error(notification, exc, now)
        except requests.Timeout as exc:
            self.__mark_unknown(notification, exc, now)
        except requests.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            if status_code is None or status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
                self.__mark_unknown(notification, exc, now)
            else:
                self.__mark_error(notification, exc, now)
        except requests.ConnectionError as exc:
            if self.__is_pre_send_connection_error(exc):
                self.__mark_error(notification, exc, now)
            else:
                self.__mark_unknown(notification, exc, now)
        except requests.RequestException as exc:
            self.__mark_unknown(notification, exc, now)
        except Exception as exc:
            self.__mark_unknown(notification, exc, now)
        else:
            self.__mark_accepted(notification, data, now)

        self.__logger.debug(
            f'Notification {notification.id} after dispatch: '
            f'status={notification.status} attempts={notification.attempts}'
        )

    def __mark_accepted(self, notification, data, now):
        message_id = None
        raw_status = None
        if isinstance(data, dict):
            key = data.get('key')
            if isinstance(key, dict):
                message_id = key.get('id')
            message_id = message_id or data.get('id')
            raw_status = data.get('status')

        # Always replace the id with the one from the latest accepted attempt,
        # including None when Evolution does not return an id.
        notification.message_id = message_id

        mapped_status = self.__map_status(raw_status) or NotificationStatus.PENDING
        if mapped_status == NotificationStatus.ERROR:
            reason = f'Evolution accepted the request but reported status={raw_status}'
            if self.__is_group(notification):
                reason += '; delivery for a group is ambiguous.'
                self.__mark_group_error_unknown(
                    notification,
                    now,
                    expired=False,
                    reason=reason,
                    delay=self.__unknown_grace,
                )
            else:
                notification.status = NotificationStatus.ERROR
                notification.last_error = reason
                self.__schedule_retry_or_alert(notification, now)
            return

        notification.status = mapped_status
        notification.last_error = None
        notification.next_attempt_at = None
        if mapped_status == NotificationStatus.DELIVERED:
            notification.delivered_at = notification.delivered_at or now

        self.__logger.info(
            f'Notification {notification.id} accepted by Evolution '
            f'(message_id={notification.message_id})'
        )

    def __mark_error(self, notification, exc, now):
        notification.status = NotificationStatus.ERROR
        notification.last_error = str(exc)
        self.__schedule_retry_or_alert(notification, now)
        self.__logger.warning(
            f'Notification {notification.id} failed: {notification.last_error}'
        )

    def __mark_unknown(self, notification, exc, now):
        notification.status = NotificationStatus.UNKNOWN
        notification.last_error = str(exc)
        notification.next_attempt_at = now + timedelta(seconds=self.__unknown_grace)
        self.__logger.warning(
            f'Notification {notification.id} has an uncertain outcome: '
            f'{notification.last_error}'
        )

    def __schedule_retry_or_alert(self, notification, now):
        if notification.attempts >= self.__max_attempts:
            notification.next_attempt_at = None
            self.__alert_persistent_failure(notification, now)
            return

        delay = min(
            self.__backoff_base * (2 ** max(notification.attempts - 1, 0)),
            self.__backoff_max,
        )
        notification.next_attempt_at = now + timedelta(seconds=delay)

    def __alert_persistent_failure(self, notification, now):
        if notification.alerted_at is not None:
            return
        notification.alerted_at = now
        self.__logger.critical(
            f'Notification {notification.id} to {notification.recipient} '
            f'failed after {notification.attempts} attempt(s). '
            f'Last error: {notification.last_error}'
        )

    def __reconcile_one(self, notification, now):
        try:
            status = None
            message_id = notification.message_id

            if message_id:
                status = self.__status_repository.get_status(message_id)
            else:
                message_id = self.__status_repository.find_message_by_text(
                    notification.recipient,
                    notification.message,
                    self.__message_since(notification, now),
                )
                if message_id:
                    notification.message_id = message_id
                    status = self.__status_repository.get_status(message_id)
        except Exception as exc:
            self.__logger.error(
                f'Could not reconcile notification {notification.id}: {exc}'
            )
            return

        mapped_status = self.__map_status(status)
        expired = self.__is_expired(notification, now)
        try:
            current_status = NotificationStatus(notification.status)
        except ValueError:
            self.__logger.error(
                f'Notification {notification.id} has an invalid status: '
                f'{notification.status}'
            )
            return

        if current_status == NotificationStatus.UNKNOWN:
            self.__reconcile_unknown(notification, mapped_status, now, expired)
        else:
            self.__reconcile_tracked(notification, mapped_status, now, expired)

        self.__logger.debug(
            f'Notification {notification.id} after reconciliation: '
            f'status={notification.status} message_id={notification.message_id}'
        )

    def __reconcile_unknown(self, notification, mapped_status, now, expired):
        if mapped_status == NotificationStatus.DELIVERED:
            self.__set_delivered(notification, now)
            return

        if mapped_status in {
            NotificationStatus.PENDING,
            NotificationStatus.SERVER_ACK,
        }:
            notification.status = mapped_status
            notification.next_attempt_at = None
            if expired:
                notification.last_error = self.__max_age_error_message(notification)
                self.__alert_max_age(notification, now)
            else:
                notification.last_error = None
            return

        if mapped_status == NotificationStatus.ERROR:
            if self.__is_group(notification):
                self.__mark_group_error_unknown(
                    notification,
                    now,
                    expired=expired,
                    reason=(
                        'Evolution reported a delivery failure for a group '
                        'message; delivery is ambiguous.'
                    ),
                )
                return
            notification.status = NotificationStatus.ERROR
            if expired:
                notification.next_attempt_at = None
                notification.last_error = self.__max_age_error_message(notification)
                self.__alert_max_age(notification, now)
            else:
                notification.last_error = 'Evolution reported a delivery failure.'
                self.__schedule_retry_or_alert(notification, now)
            return

        if notification.message_id:
            self.__handle_unknown_with_message_id(notification, now, expired)
            return

        self.__handle_unknown_without_message(notification, now, expired)

    def __handle_unknown_with_message_id(self, notification, now, expired):
        # Evolution returned a message id, so the request was accepted. Do
        # not resend while the status is still missing; keep checking less
        # frequently and alert the operator once.
        notification.status = NotificationStatus.UNKNOWN
        notification.next_attempt_at = now + timedelta(seconds=self.__pending_stale)
        if expired:
            notification.last_error = self.__max_age_error_message(notification)
            self.__alert_max_age(notification, now)
            return

        notification.last_error = (
            'Evolution returned a message id but has no delivery status.'
        )
        self.__alert_stale_pending(notification, now)

    def __handle_unknown_without_message(self, notification, now, expired):
        if expired:
            notification.status = NotificationStatus.UNKNOWN
            notification.next_attempt_at = now + timedelta(seconds=self.__pending_stale)
            notification.last_error = self.__max_age_error_message(notification)
            self.__alert_max_age(notification, now)
            return

        # The message could not be found in Evolution. Only retry after the
        # grace period, so a slow write in the Evolution database cannot cause
        # a duplicate notification.
        if (
            notification.next_attempt_at is not None
            and notification.next_attempt_at > now
        ):
            return

        if notification.attempts >= self.__max_attempts:
            notification.status = NotificationStatus.ERROR
            notification.last_error = (
                'Uncertain delivery outcome and message was not found in Evolution.'
            )
            notification.next_attempt_at = None
            self.__alert_persistent_failure(notification, now)
            return

        notification.status = NotificationStatus.QUEUED
        notification.next_attempt_at = now
        notification.last_error = (
            'Uncertain delivery outcome; message was not found in Evolution. '
            'Requeued for another attempt.'
        )
        self.__logger.warning(
            f'Notification {notification.id} was not found in Evolution and '
            'will be retried.'
        )

    def __reconcile_tracked(self, notification, mapped_status, now, expired):
        if mapped_status == NotificationStatus.DELIVERED:
            self.__set_delivered(notification, now)
            return

        if mapped_status in {
            NotificationStatus.PENDING,
            NotificationStatus.SERVER_ACK,
        }:
            notification.status = mapped_status
            notification.next_attempt_at = None
            if expired:
                notification.last_error = self.__max_age_error_message(notification)
                self.__alert_max_age(notification, now)
                return

            notification.last_error = None
            reference = notification.last_attempt_at or notification.created_at
            if reference is not None and now - reference >= timedelta(
                seconds=self.__pending_stale
            ):
                self.__alert_stale_pending(notification, now)
            return

        if mapped_status == NotificationStatus.ERROR:
            if self.__is_group(notification):
                self.__mark_group_error_unknown(
                    notification,
                    now,
                    expired=expired,
                    reason=(
                        'Evolution reported a delivery failure for a group '
                        'message; delivery is ambiguous.'
                    ),
                )
                return
            notification.status = NotificationStatus.ERROR
            if expired:
                notification.next_attempt_at = None
                notification.last_error = self.__max_age_error_message(notification)
                self.__alert_max_age(notification, now)
            else:
                notification.last_error = 'Evolution reported a delivery failure.'
                self.__schedule_retry_or_alert(notification, now)
            return

        reference = notification.last_attempt_at or notification.created_at
        if expired:
            notification.status = NotificationStatus.UNKNOWN
            notification.next_attempt_at = now + timedelta(seconds=self.__pending_stale)
            notification.last_error = self.__max_age_error_message(notification)
            self.__alert_max_age(notification, now)
            return

        if reference is not None and now - reference >= timedelta(
            seconds=self.__pending_stale
        ):
            notification.status = NotificationStatus.UNKNOWN
            notification.next_attempt_at = now + timedelta(seconds=self.__unknown_grace)
            notification.last_error = (
                'Evolution has no status for this message after the stale period.'
            )
            self.__alert_stale_pending(notification, now)

    @staticmethod
    def __set_delivered(notification, now):
        notification.status = NotificationStatus.DELIVERED
        notification.delivered_at = notification.delivered_at or now
        notification.next_attempt_at = None
        notification.last_error = None

    def __mark_group_error_unknown(
        self,
        notification,
        now,
        expired,
        reason,
        delay=None,
    ):
        """Keep ambiguous group failures as UNKNOWN instead of resending."""
        notification.status = NotificationStatus.UNKNOWN
        if delay is None:
            delay = self.__pending_stale
        notification.next_attempt_at = now + timedelta(seconds=delay)
        if expired:
            notification.last_error = reason
            notification.last_error = self.__max_age_error_message(notification)
            self.__alert_max_age(notification, now)
            return
        notification.last_error = reason
        self.__alert_stale_pending(notification, now)

    @staticmethod
    def __is_group(notification) -> bool:
        recipient = notification.recipient or ''
        return str(recipient).lower().endswith('@g.us')

    @staticmethod
    def __is_pre_send_connection_error(exc) -> bool:
        """Return True when the failure proves the POST was never sent."""
        if isinstance(
            exc,
            (requests.ConnectTimeout, requests.exceptions.SSLError),
        ):
            return True

        current = exc
        seen = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(current, (ConnectionRefusedError, socket.gaierror)):
                return True
            if type(current).__name__ in {
                'NewConnectionError',
                'NameResolutionError',
            }:
                return True
            current = current.__cause__ or current.__context__

        text = str(exc).lower()
        return any(
            marker in text
            for marker in (
                'connection refused',
                'failed to establish a new connection',
                'name or service not known',
                'nodename nor servname',
                'temporary failure in name resolution',
                'getaddrinfo failed',
            )
        )

    def __alert_stale_pending(self, notification, now):
        if notification.alerted_at is not None:
            return
        notification.alerted_at = now
        self.__logger.critical(
            f'Notification {notification.id} to {notification.recipient} has '
            f'been in status {notification.status} without progress. '
            'Manual verification may be required.'
        )

    def __alert_max_age(self, notification, now):
        if notification.max_age_alerted_at is not None:
            return
        notification.max_age_alerted_at = now
        notification.alerted_at = notification.alerted_at or now
        self.__logger.critical(
            f'Notification {notification.id} to {notification.recipient} '
            f'exceeded the maximum age of {self.__max_age_hours}h '
            f'(status={notification.status}) and will not be retried '
            'automatically. Manual verification is required.'
        )

    def __max_age_error_message(self, notification):
        message = (
            f'Notification exceeded the maximum age of {self.__max_age_hours}h '
            'and will not be retried automatically.'
        )
        if notification.last_error and 'maximum age' not in notification.last_error:
            message += f' Previous error: {notification.last_error}'
        return message

    def __is_expired(self, notification, now):
        if notification.created_at is None:
            return False
        return notification.created_at < self.__max_age_cutoff(now)

    def __max_age_cutoff(self, now):
        return now - timedelta(hours=self.__max_age_hours)

    def __message_since(self, notification, now):
        reference = notification.last_attempt_at or notification.created_at or now
        return int(reference.timestamp()) - self.__reconciliation_grace

    def __map_status(self, status: str | None) -> NotificationStatus | None:
        if not status or not isinstance(status, str):
            return None
        return self.__EVOLUTION_STATUS_MAP.get(status.upper())
