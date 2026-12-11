from datetime import datetime, timedelta
from unittest.mock import Mock

import requests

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

    def build_service(self, whatsapp=None, status_repository=None):
        return NotificationService(
            whatsapp_service=whatsapp or FakeWhatsappService(),
            status_repository=status_repository or FakeStatusRepository(),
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
