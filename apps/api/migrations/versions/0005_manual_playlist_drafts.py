"""manual playlist drafts and export history

Revision ID: 0005_manual_playlist_drafts
Revises: 0004_saved_flows
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_manual_playlist_drafts"
down_revision = "0004_saved_flows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "playlist_drafts",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="draft"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_playlist_drafts_created", "playlist_drafts", ["created_at"])
    op.create_table(
        "playlist_draft_tracks",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("draft_id", sa.Integer, sa.ForeignKey("playlist_drafts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("track_id", sa.Integer, sa.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("draft_id", "position", name="uq_playlist_draft_position"),
        sa.UniqueConstraint("draft_id", "track_id", name="uq_playlist_draft_track"),
    )
    op.create_index("ix_playlist_draft_tracks_draft", "playlist_draft_tracks", ["draft_id"])
    op.create_table(
        "playlist_draft_exports",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("draft_id", sa.Integer, sa.ForeignKey("playlist_drafts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("external_playlist_id", sa.String(128), nullable=True),
        sa.Column("external_playlist_url", sa.String(512), nullable=True),
        sa.Column("exported_track_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("skipped_track_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("skipped_tracks_json", sa.Text, nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="success"),
        sa.Column("error_summary", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_playlist_draft_exports_draft", "playlist_draft_exports", ["draft_id"])


def downgrade() -> None:
    op.drop_index("ix_playlist_draft_exports_draft", table_name="playlist_draft_exports")
    op.drop_table("playlist_draft_exports")
    op.drop_index("ix_playlist_draft_tracks_draft", table_name="playlist_draft_tracks")
    op.drop_table("playlist_draft_tracks")
    op.drop_index("ix_playlist_drafts_created", table_name="playlist_drafts")
    op.drop_table("playlist_drafts")
