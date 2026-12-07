"""add session-scoped library membership and legacy claims

Revision ID: 0010_session_library_membership
Revises: 0009_session_ownership_saved_flows_drafts
Create Date: 2026-01-01 00:00:00.000000

ProviderTrack becomes the user-specific library membership row while Track
stays the shared canonical metadata. Existing provider_tracks keep a NULL
session_id until the explicit, one-time legacy claim assigns them. They are
never auto-assigned to a new browser session.

Downgrade notes:
- ``legacy_claims`` is dropped.
- ``provider_tracks.session_id`` is dropped and the old global uniqueness on
  (provider, provider_track_id) is restored.
- The downgrade fails if two sessions imported the same provider track,
  because that data cannot be represented by the old global constraint.
  Resolve/export those duplicates before downgrading.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0010_session_library_membership"
down_revision = "0009_session_ownership_saved_flows_drafts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("provider_tracks", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "session_id",
                sa.Integer,
                sa.ForeignKey(
                    "sessions.id",
                    ondelete="CASCADE",
                    name="fk_provider_tracks_session_id",
                ),
                nullable=True,
            )
        )
        batch_op.drop_constraint("uq_provider_track", type_="unique")
        batch_op.create_unique_constraint(
            "uq_provider_track_session",
            ["session_id", "provider", "provider_track_id"],
        )
        batch_op.create_index(
            "ix_provider_tracks_session", ["session_id"]
        )

    op.create_table(
        "legacy_claims",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("token_hash", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "claimed_by_session_id",
            sa.Integer,
            sa.ForeignKey("sessions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("token_hash", name="uq_legacy_claim_token_hash"),
        sa.Index("ix_legacy_claims_expires", "expires_at"),
    )


def downgrade() -> None:
    op.drop_table("legacy_claims")

    # The old global uniqueness cannot hold if two sessions imported the same
    # provider track. Refuse rather than silently deleting one membership.
    bind = op.get_bind()
    duplicates = bind.execute(
        sa.text(
            "SELECT provider, provider_track_id, COUNT(*) AS n "
            "FROM provider_tracks "
            "GROUP BY provider, provider_track_id "
            "HAVING COUNT(*) > 1 LIMIT 1"
        )
    ).fetchone()
    if duplicates is not None:
        raise RuntimeError(
            "cannot downgrade 0010: duplicate provider_tracks across sessions "
            f"({duplicates[0]}:{duplicates[1]}). Export or remove one "
            "membership first."
        )

    with op.batch_alter_table("provider_tracks", schema=None) as batch_op:
        batch_op.drop_index("ix_provider_tracks_session")
        batch_op.drop_constraint("uq_provider_track_session", type_="unique")
        batch_op.create_unique_constraint(
            "uq_provider_track", ["provider", "provider_track_id"]
        )
        batch_op.drop_column("session_id")
