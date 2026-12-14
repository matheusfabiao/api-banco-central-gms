from datetime import datetime, timedelta
from unittest.mock import Mock

import requests

from config.database import database
from config.settings import settings
from enums.notification_status import NotificationStatus
from services.notification_service import NotificationService
from tests.base import DatabaseTestCase


class FakeWhatsappService:
    def __init__(self, result=None, error=None):
        self.result = result or {}
        self.error = error
        self.calls = []

    def send_message(self, recipient, text):
        self.calls.append((recipient, text))
        if self.error is not None:
            raise self.error
        return self.result


class FakeStatusRepository:
    def __init__(self, status=None, message_id=None, error=None):
        self.status = status
        self.message_id = message_id
        self.error = error
        self.get_status_calls = []
        self.find_calls = []

    def get_status(self, message_id):
        self.get_status_calls.append(message_id)
        if self.error is not None:
            raise self.error
        return self.status

    def find_message_by_text(self, recipient, message, since_timestamp):
        self.find_calls.append((recipient, message, since_timestamp))
        if self.error is not None:
            raise self.error
        return self.message_id


class NotificationServiceTest(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.__original_max_attempts = settings.NOTIFICATION_MAX_ATTEMPTS
        self.__original_max_age_hours = settings.NOTIFICATION_MAX_AGE_HOURS
        settings.NOTIFICATION_MAX_ATTEMPTS = 5
        settings.NOTIFICATION_MAX_AGE_HOURS = 24

    def tearDown(self):
        settings.NOTIFICATION_MAX_ATTEMPTS = self.__original_max_attempts
        settings.NOTIFICATION_MAX_AGE_HOURS = self.__original_max_age_hours
        super().tearDown()

    def build_service(self, whatsapp=None, status_repository=None, now=None):
        return NotificationService(
            whatsapp_service=whatsapp or FakeWhatsappService(),
            status_repository=status_repository or FakeStatusRepository(),
            now=now,
        )

    def test_dispatch_sends_queued_notification(self):
        notification_id = self.create_notification()
        whatsapp = FakeWhatsappService(
            result={'key': {'id': 'wamid.1'}, 'status': 'PENDING'}
        )

        processed = self.build_service(whatsapp=whatsapp).dispatch()

        self.assertEqual(processed, 1)
        self.assertEqual(
            whatsapp.calls,
            [('123456789@g.us', 'notification body')],
        )
        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.PENDING,
        )
        self.assertEqual(notification.message_id, 'wamid.1')
        self.assertEqual(notification.attempts, 1)
        self.assertIsNone(notification.next_attempt_at)
        self.assertIsNone(notification.last_error)

    def test_dispatch_skips_delivered_notification(self):
        self.create_notification(status=NotificationStatus.DELIVERED)
        whatsapp = FakeWhatsappService()

        processed = self.build_service(whatsapp=whatsapp).dispatch()

        self.assertEqual(processed, 0)
        self.assertEqual(whatsapp.calls, [])

    def test_dispatch_skips_queued_notification_older_than_max_age(self):
        self.create_notification(
            created_at=datetime.now() - timedelta(hours=25),
        )
        whatsapp = FakeWhatsappService()

        processed = self.build_service(whatsapp=whatsapp).dispatch()

        self.assertEqual(processed, 0)
        self.assertEqual(whatsapp.calls, [])

    def test_dispatch_skips_error_notification_older_than_max_age(self):
        self.create_notification(
            status=NotificationStatus.ERROR,
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
            created_at=datetime.now() - timedelta(hours=25),
        )
        whatsapp = FakeWhatsappService()

        processed = self.build_service(whatsapp=whatsapp).dispatch()

        self.assertEqual(processed, 0)
        self.assertEqual(whatsapp.calls, [])

    def test_reconcile_expires_old_queued_notification(self):
        notification_id = self.create_notification(
            created_at=datetime.now() - timedelta(hours=25),
        )

        self.build_service(status_repository=FakeStatusRepository()).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.ERROR,
        )
        self.assertIsNone(notification.next_attempt_at)
        self.assertIsNotNone(notification.max_age_alerted_at)
        self.assertIn('maximum age', notification.last_error)

    def test_reconcile_alerts_expired_pending_without_retry(self):
        notification_id = self.create_notification(
            status=NotificationStatus.PENDING,
            message_id='wamid.5',
            attempts=1,
            last_attempt_at=datetime.now() - timedelta(hours=25),
            created_at=datetime.now() - timedelta(hours=25),
            alerted_at=datetime.now() - timedelta(hours=2),
        )
        repository = FakeStatusRepository(status='PENDING')

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.PENDING,
        )
        self.assertIsNone(notification.next_attempt_at)
        self.assertIsNotNone(notification.max_age_alerted_at)
        self.assertIn('maximum age', notification.last_error)

    def test_reconcile_does_not_requeue_expired_unknown(self):
        notification_id = self.create_notification(
            status=NotificationStatus.UNKNOWN,
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
            last_attempt_at=datetime.now() - timedelta(hours=25),
            created_at=datetime.now() - timedelta(hours=25),
        )
        repository = FakeStatusRepository()

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )
        self.assertGreater(notification.next_attempt_at, datetime.now())
        self.assertIsNotNone(notification.max_age_alerted_at)
        self.assertIn('maximum age', notification.last_error)

    def test_dispatch_http_400_schedules_exponential_backoff(self):
        response = Mock()
        response.status_code = 400
        whatsapp = FakeWhatsappService(
            error=requests.HTTPError('bad request', response=response)
        )
        notification_id = self.create_notification()
        before = datetime.now()

        service = self.build_service(whatsapp=whatsapp)
        self.assertEqual(service.dispatch(), 1)

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.ERROR,
        )
        self.assertEqual(notification.attempts, 1)
        self.assertGreater(notification.next_attempt_at, before)
        self.assertIsNone(notification.alerted_at)

        self.assertEqual(service.dispatch(), 0)
        self.assertEqual(len(whatsapp.calls), 1)

    def test_dispatch_http_500_is_unknown(self):
        response = Mock()
        response.status_code = 500
        whatsapp = FakeWhatsappService(
            error=requests.HTTPError('server error', response=response)
        )
        notification_id = self.create_notification()

        self.build_service(whatsapp=whatsapp).dispatch()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )
        self.assertIsNotNone(notification.next_attempt_at)
        self.assertIsNotNone(notification.last_error)

    def test_dispatch_timeout_is_unknown(self):
        whatsapp = FakeWhatsappService(error=requests.Timeout('timeout'))
        notification_id = self.create_notification()

        self.build_service(whatsapp=whatsapp).dispatch()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )

    def test_dispatch_connect_timeout_is_error(self):
        whatsapp = FakeWhatsappService(error=requests.ConnectTimeout('connect timeout'))
        notification_id = self.create_notification()

        self.build_service(whatsapp=whatsapp).dispatch()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.ERROR,
        )

    def test_dispatch_stops_after_max_attempts_and_alerts(self):
        settings.NOTIFICATION_MAX_ATTEMPTS = 1
        whatsapp = FakeWhatsappService(
            error=requests.ConnectionError('connection refused')
        )
        notification_id = self.create_notification()

        self.build_service(whatsapp=whatsapp).dispatch()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.ERROR,
        )
        self.assertIsNone(notification.next_attempt_at)
        self.assertIsNotNone(notification.alerted_at)

    def test_reconcile_marks_delivered(self):
        notification_id = self.create_notification(
            status=NotificationStatus.PENDING,
            message_id='wamid.1',
            attempts=1,
        )
        repository = FakeStatusRepository(status='DELIVERED')

        processed = self.build_service(status_repository=repository).reconcile()

        self.assertEqual(processed, 1)
        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.DELIVERED,
        )
        self.assertIsNotNone(notification.delivered_at)
        self.assertIsNone(notification.next_attempt_at)

    def test_reconcile_unknown_finds_message_by_text(self):
        notification_id = self.create_notification(
            status=NotificationStatus.UNKNOWN,
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        repository = FakeStatusRepository(
            status='SERVER_ACK',
            message_id='wamid.2',
        )

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(notification.message_id, 'wamid.2')
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.SERVER_ACK,
        )
        self.assertIsNone(notification.next_attempt_at)
        self.assertEqual(len(repository.find_calls), 1)

    def test_reconcile_unknown_without_message_requeues(self):
        notification_id = self.create_notification(
            status=NotificationStatus.UNKNOWN,
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        repository = FakeStatusRepository()

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.QUEUED,
        )
        self.assertLessEqual(notification.next_attempt_at, datetime.now())
        self.assertIn('Requeued', notification.last_error)

    def test_reconcile_unknown_without_message_alerts_after_max_attempts(self):
        settings.NOTIFICATION_MAX_ATTEMPTS = 1
        notification_id = self.create_notification(
            status=NotificationStatus.UNKNOWN,
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        repository = FakeStatusRepository()

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.ERROR,
        )
        self.assertIsNone(notification.next_attempt_at)
        self.assertIsNotNone(notification.alerted_at)

    def test_reconcile_keeps_status_when_repository_fails(self):
        notification_id = self.create_notification(
            status=NotificationStatus.UNKNOWN,
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
            last_error='original timeout',
        )
        repository = FakeStatusRepository(error=RuntimeError('database down'))

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )
        self.assertEqual(notification.last_error, 'original timeout')
        self.assertIsNotNone(notification.next_attempt_at)

    def test_reconcile_unknown_with_message_id_and_no_status_is_not_retried(self):
        notification_id = self.create_notification(
            status=NotificationStatus.UNKNOWN,
            message_id='wamid.4',
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        repository = FakeStatusRepository()

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )
        self.assertGreater(notification.next_attempt_at, datetime.now())
        self.assertIsNotNone(notification.alerted_at)
        self.assertIn('has no delivery status', notification.last_error)

    def test_reconcile_stale_pending_marks_unknown_and_alerts(self):
        notification_id = self.create_notification(
            status=NotificationStatus.PENDING,
            message_id='wamid.3',
            attempts=1,
            last_attempt_at=datetime.now() - timedelta(hours=2),
        )
        repository = FakeStatusRepository()

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )
        self.assertIsNotNone(notification.next_attempt_at)
        self.assertIsNotNone(notification.alerted_at)

    def test_dispatch_updates_message_id_on_each_accepted_attempt(self):
        notification_id = self.create_notification(
            status=NotificationStatus.ERROR,
            message_id='wamid.old',
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        whatsapp = FakeWhatsappService(
            result={'key': {'id': 'wamid.new'}, 'status': 'PENDING'}
        )

        processed = self.build_service(whatsapp=whatsapp).dispatch()

        self.assertEqual(processed, 1)
        notification = self.get_notification(notification_id)
        self.assertEqual(notification.message_id, 'wamid.new')
        self.assertEqual(notification.attempts, 2)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.PENDING,
        )

    def test_dispatch_clears_previous_message_id_when_response_has_no_id(self):
        notification_id = self.create_notification(
            status=NotificationStatus.ERROR,
            message_id='wamid.old',
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        whatsapp = FakeWhatsappService(result={'status': 'PENDING'})
        repository = FakeStatusRepository(
            status='DELIVERED',
            message_id='wamid.found',
        )

        self.build_service(
            whatsapp=whatsapp,
            status_repository=repository,
        ).dispatch()
        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(repository.get_status_calls, ['wamid.found'])
        self.assertEqual(len(repository.find_calls), 1)
        self.assertEqual(repository.find_calls[0][0], notification.recipient)
        self.assertEqual(
            repository.find_calls[0][2],
            int(notification.last_attempt_at.timestamp())
            - settings.NOTIFICATION_RECONCILIATION_GRACE_SECONDS,
        )
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.DELIVERED,
        )

    def test_dispatch_uncertain_outcome_clears_old_id_and_reconciles_by_text(self):
        notification_id = self.create_notification(
            status=NotificationStatus.ERROR,
            message_id='wamid.old',
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        whatsapp = FakeWhatsappService(error=requests.Timeout('read timeout'))
        repository = FakeStatusRepository(
            status='DELIVERED',
            message_id='wamid.new',
        )

        self.build_service(
            whatsapp=whatsapp,
            status_repository=repository,
        ).dispatch()
        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )
        self.assertIsNone(notification.message_id)
        with database.session_scope() as session:
            session.get(type(notification), notification.id).next_attempt_at = (
                datetime.now() - timedelta(minutes=1)
            )

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(repository.get_status_calls, ['wamid.new'])
        self.assertEqual(len(repository.find_calls), 1)
        self.assertEqual(
            repository.find_calls[0][2],
            int(notification.last_attempt_at.timestamp())
            - settings.NOTIFICATION_RECONCILIATION_GRACE_SECONDS,
        )
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.DELIVERED,
        )

    def test_reconcile_finds_message_using_current_attempt_window(self):
        now = datetime(2026, 12, 14, 12, 0)
        last_attempt = now - timedelta(minutes=2)
        notification_id = self.create_notification(
            status=NotificationStatus.UNKNOWN,
            attempts=2,
            created_at=now - timedelta(hours=3),
            last_attempt_at=last_attempt,
            next_attempt_at=now - timedelta(minutes=1),
        )
        repository = FakeStatusRepository(
            status='DELIVERY_ACK',
            message_id='wamid.current',
        )

        self.build_service(
            status_repository=repository,
            now=lambda: now,
        ).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            repository.find_calls[0][2],
            int(last_attempt.timestamp())
            - settings.NOTIFICATION_RECONCILIATION_GRACE_SECONDS,
        )
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.DELIVERED,
        )
        self.assertIsNotNone(notification.delivered_at)

    def test_reconcile_delivery_ack_marks_delivered(self):
        notification_id = self.create_notification(
            status=NotificationStatus.PENDING,
            message_id='wamid.1',
            attempts=1,
        )
        repository = FakeStatusRepository(status='DELIVERY_ACK')

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.DELIVERED,
        )
        self.assertIsNotNone(notification.delivered_at)

    def test_reconcile_server_ack_is_not_delivered(self):
        notification_id = self.create_notification(
            status=NotificationStatus.PENDING,
            message_id='wamid.1',
            attempts=1,
        )
        repository = FakeStatusRepository(status='SERVER_ACK')

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.SERVER_ACK,
        )
        self.assertIsNone(notification.delivered_at)

    def test_mark_accepted_error_sets_error_and_schedules_retry(self):
        before = datetime.now()
        notification_id = self.create_notification(
            recipient='5511999999999@s.whatsapp.net',
        )
        whatsapp = FakeWhatsappService(
            result={'key': {'id': 'wamid.err'}, 'status': 'ERROR'}
        )

        self.build_service(whatsapp=whatsapp).dispatch()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.ERROR,
        )
        self.assertEqual(notification.message_id, 'wamid.err')
        self.assertGreater(notification.next_attempt_at, before)
        self.assertIsNone(notification.alerted_at)
        self.assertIn('status=ERROR', notification.last_error)

    def test_mark_accepted_group_error_is_unknown_without_retry(self):
        before = datetime.now()
        notification_id = self.create_notification()
        whatsapp = FakeWhatsappService(
            result={'key': {'id': 'wamid.err'}, 'status': 'ERROR'}
        )
        service = self.build_service(whatsapp=whatsapp)

        self.assertEqual(service.dispatch(), 1)

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )
        self.assertEqual(notification.message_id, 'wamid.err')
        self.assertGreater(notification.next_attempt_at, before)
        self.assertIn('ambiguous', notification.last_error)
        self.assertEqual(service.dispatch(), 0)
        self.assertEqual(len(whatsapp.calls), 1)

    def test_reconcile_group_error_does_not_requeue(self):
        notification_id = self.create_notification(
            status=NotificationStatus.PENDING,
            message_id='wamid.1',
            attempts=1,
            last_attempt_at=datetime.now(),
        )
        repository = FakeStatusRepository(status='ERROR')
        whatsapp = FakeWhatsappService(
            result={'key': {'id': 'wamid.2'}, 'status': 'PENDING'}
        )
        service = self.build_service(
            whatsapp=whatsapp,
            status_repository=repository,
        )

        service.reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )
        self.assertIsNotNone(notification.next_attempt_at)
        self.assertIsNotNone(notification.alerted_at)
        self.assertGreater(notification.next_attempt_at, datetime.now())
        self.assertEqual(service.dispatch(), 0)
        self.assertEqual(whatsapp.calls, [])

    def test_reconcile_unknown_group_error_stays_unknown(self):
        notification_id = self.create_notification(
            status=NotificationStatus.UNKNOWN,
            message_id='wamid.1',
            attempts=1,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        repository = FakeStatusRepository(status='ERROR')

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )
        self.assertGreater(notification.next_attempt_at, datetime.now())

    def test_reconcile_non_group_error_schedules_retry(self):
        notification_id = self.create_notification(
            status=NotificationStatus.PENDING,
            recipient='5511999999999@s.whatsapp.net',
            message_id='wamid.1',
            attempts=1,
            last_attempt_at=datetime.now(),
        )
        repository = FakeStatusRepository(status='ERROR')

        self.build_service(status_repository=repository).reconcile()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.ERROR,
        )
        self.assertIsNotNone(notification.next_attempt_at)

    def test_dispatch_connection_reset_is_unknown(self):
        notification_id = self.create_notification()
        whatsapp = FakeWhatsappService(
            error=requests.ConnectionError('connection reset by peer')
        )

        self.build_service(whatsapp=whatsapp).dispatch()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )

    def test_dispatch_connection_refused_is_definitive_error(self):
        notification_id = self.create_notification()
        whatsapp = FakeWhatsappService(
            error=requests.ConnectionError('connection refused')
        )

        self.build_service(whatsapp=whatsapp).dispatch()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.ERROR,
        )

    def test_dispatch_read_timeout_is_unknown(self):
        notification_id = self.create_notification()
        whatsapp = FakeWhatsappService(error=requests.ReadTimeout('read timeout'))

        self.build_service(whatsapp=whatsapp).dispatch()

        notification = self.get_notification(notification_id)
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.UNKNOWN,
        )

    def test_dispatch_respects_max_attempts_for_queued(self):
        settings.NOTIFICATION_MAX_ATTEMPTS = 2
        self.create_notification(
            status=NotificationStatus.QUEUED,
            attempts=2,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        whatsapp = FakeWhatsappService(
            result={'key': {'id': 'wamid.1'}, 'status': 'PENDING'}
        )

        processed = self.build_service(whatsapp=whatsapp).dispatch()

        self.assertEqual(processed, 0)
        self.assertEqual(whatsapp.calls, [])

    def test_dispatch_respects_max_attempts_for_error(self):
        settings.NOTIFICATION_MAX_ATTEMPTS = 2
        self.create_notification(
            status=NotificationStatus.ERROR,
            attempts=2,
            next_attempt_at=datetime.now() - timedelta(minutes=1),
        )
        whatsapp = FakeWhatsappService(
            result={'key': {'id': 'wamid.1'}, 'status': 'PENDING'}
        )

        processed = self.build_service(whatsapp=whatsapp).dispatch()

        self.assertEqual(processed, 0)
        self.assertEqual(whatsapp.calls, [])
