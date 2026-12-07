"""add session ownership to saved_flows and playlist_drafts

Revision ID: 0009_session_ownership_saved_flows_drafts
Revises: 0008_oauth_attempts
Create Date: 2026-01-01 00:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0009_session_ownership_saved_flows_drafts"
down_revision = "0008_oauth_attempts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("saved_flows", schema=None) as batch_op:
        batch_op.add_column(sa.Column("session_id", sa.Integer, sa.ForeignKey("sessions.id", ondelete="CASCADE", name="fk_saved_flows_session_id"), nullable=True))
    with op.batch_alter_table("playlist_drafts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("session_id", sa.Integer, sa.ForeignKey("sessions.id", ondelete="CASCADE", name="fk_playlist_drafts_session_id"), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("playlist_drafts", schema=None) as batch_op:
        batch_op.drop_column("session_id")
    with op.batch_alter_table("saved_flows", schema=None) as batch_op:
        batch_op.drop_column("session_id")