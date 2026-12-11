from unittest.mock import patch

from bs4 import BeautifulSoup
from sqlalchemy import select

from config.database import database
from enums.notification_status import NotificationStatus
from models.normative import BcbNormative, CvmNormative
from models.notification import Notification
from services.bcb_service import BcbService
from services.cvm_service import CvmService
from tests.base import DatabaseTestCase

BCB_NORMATIVE = {
    'listItemId': 1,
    'title': 'Resolução BCB 1',
    'RefinableString01': 'string;#01/01/2026 10:00',
    'AssuntoNormativoOWSMTXT': '<p>Ementa da resolução BCB 1</p>',
    'ResponsavelOWSText': 'GOV',
    'TipodoNormativoOWSCHCS': 'Resolução BCB',
    'NumeroOWSNMBR': '1.0',
}

CVM_HTML = """
<article>
  <h3><a href="/legislacao/resolucoes/resol1.html">Resolução CVM 1</a></h3>
  <div class="contentDesc">Ementa da resolução CVM 1</div>
  <div class="infoItem">
    <p>01/01/2026</p>
    <p>Resoluções</p>
  </div>
</article>
"""


class BcbServiceTest(DatabaseTestCase):
    def test_handle_data_creates_normative_and_queued_notification(self):
        with patch.object(
            BcbService,
            '_BcbService__get_normatives',
            return_value=[BCB_NORMATIVE],
        ):
            service = BcbService()
            result = service.handle_data()

        self.assertEqual(len(result), 1)
        self.assertFalse(hasattr(service, '_BcbService__whatsapp_service'))

        with database.session_scope() as session:
            normatives = session.scalars(select(BcbNormative)).all()
            notifications = session.scalars(select(Notification)).all()

        self.assertEqual(len(normatives), 1)
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.bcb_normative_id, normatives[0].id)
        self.assertIsNone(notification.cvm_normative_id)
        self.assertEqual(notification.recipient, '123456789@g.us')
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.QUEUED,
        )
        self.assertEqual(notification.attempts, 0)
        self.assertIn('Resolução BCB 1', notification.message)

    def test_handle_data_does_not_duplicate_existing_normative(self):
        with patch.object(
            BcbService,
            '_BcbService__get_normatives',
            return_value=[BCB_NORMATIVE],
        ):
            service = BcbService()
            service.handle_data()
            second_result = service.handle_data()

        self.assertEqual(second_result, [])
        self.assertEqual(self.count(BcbNormative), 1)
        self.assertEqual(self.count(Notification), 1)


class CvmServiceTest(DatabaseTestCase):
    def test_handle_data_creates_normative_and_queued_notification(self):
        articles = BeautifulSoup(CVM_HTML, 'html.parser').find_all('article')

        with patch.object(
            CvmService,
            '_CvmService__get_normatives',
            return_value=articles,
        ):
            service = CvmService()
            result = service.handle_data()

        self.assertEqual(len(result), 1)
        self.assertFalse(hasattr(service, '_CvmService__whatsapp_service'))

        with database.session_scope() as session:
            normatives = session.scalars(select(CvmNormative)).all()
            notifications = session.scalars(select(Notification)).all()

        self.assertEqual(len(normatives), 1)
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.cvm_normative_id, normatives[0].id)
        self.assertIsNone(notification.bcb_normative_id)
        self.assertEqual(notification.recipient, '123456789@g.us')
        self.assertEqual(
            NotificationStatus(notification.status),
            NotificationStatus.QUEUED,
        )
        self.assertEqual(notification.attempts, 0)
        self.assertIn('Resolução CVM 1', notification.message)

    def test_handle_data_does_not_duplicate_existing_normative(self):
        articles = BeautifulSoup(CVM_HTML, 'html.parser').find_all('article')

        with patch.object(
            CvmService,
            '_CvmService__get_normatives',
            return_value=articles,
        ):
            service = CvmService()
            service.handle_data()
            second_result = service.handle_data()

        self.assertEqual(second_result, [])
        self.assertEqual(self.count(CvmNormative), 1)
        self.assertEqual(self.count(Notification), 1)
