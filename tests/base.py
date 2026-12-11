import os
import unittest
from datetime import datetime

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config.database import database
from enums.notification_status import NotificationStatus
from models.normative import BcbNormative
from models.notification import Notification


class DatabaseTestCase(unittest.TestCase):
    """Base test case backed by an isolated in-memory SQLite database."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.engine = create_engine(
            'sqlite+pysqlite:///:memory:',
            connect_args={'check_same_thread': False},
            poolclass=StaticPool,
        )
        cls.base = database.get_base()
        cls.base.metadata.create_all(cls.engine)
        cls.session_factory = sessionmaker(
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
            bind=cls.engine,
        )
        database._Database__engine = cls.engine
        database._Database__session_local = cls.session_factory

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.__normative_sequence = 0
        with self.engine.begin() as connection:
            for table in reversed(self.base.metadata.sorted_tables):
                connection.execute(table.delete())

    def create_notification(self, **overrides):
        self.__normative_sequence += 1
        normative_id = self.__normative_sequence
        payload = {
            'bcb_normative_id': normative_id,
            'recipient': os.environ['EVOLUTION_GROUP_JID'],
            'message': 'notification body',
            'status': NotificationStatus.QUEUED,
        }
        payload.update(overrides)

        with database.session_scope() as session:
            session.add(
                BcbNormative(
                    id=normative_id,
                    title=f'Normative {normative_id}',
                    date=datetime(2026, 1, 1, 10, 0),
                    content='Normative content',
                    normative_type='Resolução BCB',
                    url='https://example.test/normative',
                    responsible='GOV',
                    number=normative_id,
                )
            )
            notification = Notification(**payload)
            session.add(notification)
            session.flush()
            return notification.id

    def get_notification(self, notification_id):
        with database.session_scope() as session:
            return session.get(Notification, notification_id)

    def count(self, model):
        with database.session_scope() as session:
            return session.scalar(select(func.count()).select_from(model))
