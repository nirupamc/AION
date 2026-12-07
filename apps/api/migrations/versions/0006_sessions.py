"""add sessions table

Revision ID: 0006_sessions
Revises: 0005_manual_playlist_drafts
Create Date: 2026-01-01 00:00:00.000000

"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0006_sessions"
down_revision = "0005_manual_playlist_drafts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("token_hash", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("token_hash", name="uq_session_token_hash"),
        sa.Index("ix_sessions_created", "created_at"),
    )


def downgrade() -> None:
    op.drop_table("sessions")