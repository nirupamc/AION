"""add oauth_attempts table

Revision ID: 0008_oauth_attempts
Revises: 0007_add_session_id_to_music_accounts
Create Date: 2026-01-01 00:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0008_oauth_attempts"
down_revision = "0007_add_session_id_to_music_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "oauth_attempts",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("state", sa.String(255), nullable=False),
        sa.Column("code_verifier", sa.String(255), nullable=False),
        sa.Column("session_id", sa.Integer, sa.ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("state", name="uq_oauth_attempt_state"),
        sa.Index("ix_oauth_attempts_session", "session_id"),
        sa.Index("ix_oauth_attempts_expires", "expires_at"),
    )


def downgrade() -> None:
    op.drop_table("oauth_attempts")