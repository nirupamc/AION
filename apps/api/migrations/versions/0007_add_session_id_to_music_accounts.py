"""add session_id to music_accounts

Revision ID: 0007_add_session_id_to_music_accounts
Revises: 0006_sessions
Create Date: 2026-01-01 00:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0007_add_session_id_to_music_accounts"
down_revision = "0006_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("music_accounts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("session_id", sa.Integer, sa.ForeignKey("sessions.id", ondelete="CASCADE", name="fk_music_accounts_session_id"), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("music_accounts", schema=None) as batch_op:
        batch_op.drop_column("session_id")
