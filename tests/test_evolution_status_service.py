import json
import unittest

from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from services.evolution_status_service import EvolutionStatusRepository


class EvolutionStatusRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            'sqlite+pysqlite:///:memory:',
            connect_args={'check_same_thread': False},
            poolclass=StaticPool,
        )
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    'CREATE TABLE "Message" ('
                    'id TEXT PRIMARY KEY, '
                    'key JSON NOT NULL, '
                    'message JSON NOT NULL, '
                    '"messageTimestamp" INTEGER NOT NULL'
                    ')'
                )
            )
            connection.execute(
                text(
                    'CREATE TABLE "MessageUpdate" ('
                    'id TEXT PRIMARY KEY, '
                    '"keyId" TEXT NOT NULL, '
                    'status TEXT NOT NULL'
                    ')'
                )
            )
        self.repository = EvolutionStatusRepository(engine=self.engine)

    def tearDown(self):
        self.engine.dispose()
        super().tearDown()

    def add_message(
        self,
        message_id,
        text_value,
        remote_jid='123456789@g.us',
        from_me=True,
        timestamp=1,
    ):
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    'INSERT INTO "Message" '
                    '(id, key, message, "messageTimestamp") '
                    'VALUES (:id, :key, :message, :timestamp)'
                ),
                {
                    'id': message_id,
                    'key': json.dumps({
                        'id': message_id,
                        'remoteJid': remote_jid,
                        'fromMe': from_me,
                    }),
                    'message': json.dumps({'conversation': text_value}),
                    'timestamp': timestamp,
                },
            )

    def add_update(self, message_id, status):
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    'INSERT INTO "MessageUpdate" (id, "keyId", status) '
                    'VALUES (:id, :message_id, :status)'
                ),
                {
                    'id': f'{message_id}-{status}',
                    'message_id': message_id,
                    'status': status,
                },
            )

    def test_get_status_picks_most_advanced_status(self):
        self.add_message('wamid.1', 'hello')
        self.add_update('wamid.1', 'PENDING')
        self.add_update('wamid.1', 'SERVER_ACK')
        self.add_update('wamid.1', 'READ')

        self.assertEqual(self.repository.get_status('wamid.1'), 'DELIVERED')

    def test_get_status_returns_pending_for_message_without_updates(self):
        self.add_message('wamid.1', 'hello')

        self.assertEqual(self.repository.get_status('wamid.1'), 'PENDING')

    def test_get_status_returns_none_for_unknown_message(self):
        self.assertIsNone(self.repository.get_status('wamid.missing'))

    def test_find_message_by_text_returns_matching_outgoing_message(self):
        self.add_message('wamid.1', 'hello', timestamp=100)

        message_id = self.repository.find_message_by_text(
            '123456789@g.us',
            'hello',
            0,
        )

        self.assertEqual(message_id, 'wamid.1')

    def test_find_message_by_text_ignores_old_messages(self):
        self.add_message('wamid.1', 'hello', timestamp=10)

        message_id = self.repository.find_message_by_text(
            '123456789@g.us',
            'hello',
            100,
        )

        self.assertIsNone(message_id)

    def test_find_message_by_text_ignores_incoming_messages(self):
        self.add_message('wamid.1', 'hello', from_me=False)

        message_id = self.repository.find_message_by_text(
            '123456789@g.us',
            'hello',
            0,
        )

        self.assertIsNone(message_id)

    def test_get_status_maps_delivery_ack_to_delivered(self):
        self.add_message('wamid.1', 'hello')
        self.add_update('wamid.1', 'SERVER_ACK')
        self.add_update('wamid.1', 'DELIVERY_ACK')

        self.assertEqual(self.repository.get_status('wamid.1'), 'DELIVERED')

    def test_get_status_keeps_server_ack_as_not_delivered(self):
        self.add_message('wamid.1', 'hello')
        self.add_update('wamid.1', 'PENDING')
        self.add_update('wamid.1', 'SERVER_ACK')

        self.assertEqual(self.repository.get_status('wamid.1'), 'SERVER_ACK')

    def test_get_status_delivery_ack_wins_over_error(self):
        self.add_message('wamid.1', 'hello')
        self.add_update('wamid.1', 'ERROR')
        self.add_update('wamid.1', 'DELIVERY_ACK')

        self.assertEqual(self.repository.get_status('wamid.1'), 'DELIVERED')

    def test_find_message_by_text_picks_most_recent_in_window(self):
        self.add_message('wamid.old', 'hello', timestamp=100)
        self.add_message('wamid.new', 'hello', timestamp=200)

        message_id = self.repository.find_message_by_text(
            '123456789@g.us',
            'hello',
            150,
        )

        self.assertEqual(message_id, 'wamid.new')
