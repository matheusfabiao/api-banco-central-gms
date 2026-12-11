"""create notifications outbox table

Revision ID: f3b1c2d4e5a6
Revises: 6e72c6237389
Create Date: 2026-12-11 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f3b1c2d4e5a6'
down_revision: Union[str, Sequence[str], None] = '6e72c6237389'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'notifications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('bcb_normative_id', sa.Integer(), nullable=True),
        sa.Column('cvm_normative_id', sa.Integer(), nullable=True),
        sa.Column('message_id', sa.String(), nullable=True),
        sa.Column('recipient', sa.String(), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column(
            'status',
            sa.String(length=20),
            server_default='QUEUED',
            nullable=False,
        ),
        sa.Column(
            'attempts',
            sa.Integer(),
            server_default='0',
            nullable=False,
        ),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('next_attempt_at', sa.DateTime(), nullable=True),
        sa.Column('last_attempt_at', sa.DateTime(), nullable=True),
        sa.Column('delivered_at', sa.DateTime(), nullable=True),
        sa.Column('alerted_at', sa.DateTime(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.CheckConstraint(
            '(bcb_normative_id IS NOT NULL) <> (cvm_normative_id IS NOT NULL)',
            name='ck_notifications_one_normative',
        ),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'PENDING', 'SERVER_ACK', "
            "'DELIVERED', 'ERROR', 'UNKNOWN')",
            name='ck_notifications_status',
        ),
        sa.ForeignKeyConstraint(
            ['bcb_normative_id'],
            ['bcb_normatives.id'],
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['cvm_normative_id'],
            ['cvm_normatives.id'],
            ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'bcb_normative_id',
            'recipient',
            name='uq_notifications_bcb_normative_recipient',
        ),
        sa.UniqueConstraint(
            'cvm_normative_id',
            'recipient',
            name='uq_notifications_cvm_normative_recipient',
        ),
    )
    op.create_index(
        op.f('ix_notifications_message_id'),
        'notifications',
        ['message_id'],
        unique=False,
    )
    op.create_index(
        op.f('ix_notifications_status'),
        'notifications',
        ['status'],
        unique=False,
    )
    op.create_index(
        op.f('ix_notifications_next_attempt_at'),
        'notifications',
        ['next_attempt_at'],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        op.f('ix_notifications_next_attempt_at'),
        table_name='notifications',
    )
    op.drop_index(op.f('ix_notifications_status'), table_name='notifications')
    op.drop_index(
        op.f('ix_notifications_message_id'),
        table_name='notifications',
    )
    op.drop_table('notifications')
