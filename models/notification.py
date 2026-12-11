from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from config.database import database
from enums.notification_status import NotificationStatus


class Notification(database.get_base()):
    __tablename__ = 'notifications'
    __table_args__ = (
        CheckConstraint(
            '(bcb_normative_id IS NOT NULL) <> (cvm_normative_id IS NOT NULL)',
            name='ck_notifications_one_normative',
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'PENDING', 'SERVER_ACK', "
            "'DELIVERED', 'ERROR', 'UNKNOWN')",
            name='ck_notifications_status',
        ),
        UniqueConstraint(
            'bcb_normative_id',
            'recipient',
            name='uq_notifications_bcb_normative_recipient',
        ),
        UniqueConstraint(
            'cvm_normative_id',
            'recipient',
            name='uq_notifications_cvm_normative_recipient',
        ),
    )

    id = Column(Integer, primary_key=True)
    bcb_normative_id = Column(
        Integer,
        ForeignKey('bcb_normatives.id', ondelete='CASCADE'),
        nullable=True,
    )
    cvm_normative_id = Column(
        Integer,
        ForeignKey('cvm_normatives.id', ondelete='CASCADE'),
        nullable=True,
    )
    message_id = Column(String, nullable=True, index=True)
    recipient = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    status = Column(
        String(20),
        nullable=False,
        default=NotificationStatus.QUEUED,
        server_default=NotificationStatus.QUEUED.value,
        index=True,
    )
    attempts = Column(
        Integer,
        nullable=False,
        default=0,
        server_default='0',
    )
    last_error = Column(Text, nullable=True)
    next_attempt_at = Column(DateTime, nullable=True, index=True)
    last_attempt_at = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True)
    alerted_at = Column(DateTime, nullable=True)
    max_age_alerted_at = Column(DateTime, nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=datetime.now,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.now,
        onupdate=datetime.now,
        server_default=func.now(),
    )
