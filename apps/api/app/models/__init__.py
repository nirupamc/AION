"""ORM models for the music intelligence domain.

Domain boundary rules:
- Spotify JSON never touches these models directly.
- Track is the canonical identity. A track can have many ProviderTrack
  occurrences (one per provider) and many TrackIdentifier values
  (ISRC, MusicBrainz recording id, etc.).
- TrackAttribute stores every observation (BPM, key, energy, ...) with full
  provenance so future resolvers can pick the "current" value without losing
  history. M0 does not populate any fake attribute values.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


class Track(TimestampMixin, Base):
    __tablename__ = "tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    canonical_title: Mapped[str] = mapped_column(String(512), nullable=False)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    identifiers: Mapped[list["TrackIdentifier"]] = relationship(
        back_populates="track",
        cascade="all, delete-orphan",
    )
    provider_occurrences: Mapped[list["ProviderTrack"]] = relationship(
        back_populates="track",
        cascade="all, delete-orphan",
    )
    attributes: Mapped[list["TrackAttribute"]] = relationship(
        back_populates="track",
        cascade="all, delete-orphan",
    )
    playlist_entries: Mapped[list["PlaylistTrack"]] = relationship(
        back_populates="track",
        cascade="all, delete-orphan",
    )


class TrackIdentifier(TimestampMixin, Base):
    """External identifiers that help resolve a Track to a real-world recording."""

    __tablename__ = "track_identifiers"
    __table_args__ = (
        UniqueConstraint(
            "identifier_type", "identifier_value", name="uq_track_identifier_value"
        ),
        Index("ix_track_identifiers_track", "track_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )
    identifier_type: Mapped[str] = mapped_column(String(64), nullable=False)
    identifier_value: Mapped[str] = mapped_column(String(255), nullable=False)

    track: Mapped[Track] = relationship(back_populates="identifiers")


class ProviderTrack(TimestampMixin, Base):
    """A provider-specific occurrence of a Track.

    A given Track may have many ProviderTrack rows (Spotify, SoundCloud, etc.).
    Uniqueness is enforced on (provider, provider_track_id) so re-imports of
    the same provider track are idempotent.
    """

    __tablename__ = "provider_tracks"
    __table_args__ = (
        # ProviderTrack is the user-specific library membership row, while
        # Track holds shared canonical metadata. The same provider track may
        # therefore appear once per session, but only once within a session.
        UniqueConstraint(
            "session_id",
            "provider",
            "provider_track_id",
            name="uq_provider_track_session",
        ),
        Index("ix_provider_tracks_track", "track_id"),
        Index("ix_provider_tracks_session", "session_id"),
        Index("ix_provider_tracks_artist", "artist_display"),
        Index("ix_provider_tracks_album", "album_name"),
        Index("ix_provider_tracks_saved_at", "saved_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )
    # NULL means legacy/unclaimed data. The explicit legacy claim procedure
    # assigns it to the original AION session; it is never auto-assigned.
    session_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_track_id: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_uri: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    provider_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    raw_title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    raw_metadata: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Denormalized display/search columns derived from raw_metadata at import
    # time. They exist so that search/sort on artist/album/release can run in
    # SQL without parsing the JSON blob on every request. The canonical source
    # of truth remains raw_metadata and the TrackIdentifier rows.
    artist_display: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    album_name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    release_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    artwork_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)

    saved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    track: Mapped[Track] = relationship(back_populates="provider_occurrences")
    session: Mapped[Optional["Session"]] = relationship(
        back_populates="library_entries"
    )


class TrackAttribute(TimestampMixin, Base):
    """A single observation of a musical attribute for a Track.

    Examples of attribute_type: 'tempo_bpm', 'musical_key', 'camelot_key',
    'energy', 'danceability', 'valence', 'genre', 'mood'.

    Every observation keeps its provenance so a future resolver can choose
    the "current" value without losing history. M0 stores zero rows of this
    type — Spotify does not provide these attributes.
    """

    __tablename__ = "track_attributes"
    __table_args__ = (
        Index("ix_track_attributes_track", "track_id"),
        Index("ix_track_attributes_type", "attribute_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )

    attribute_type: Mapped[str] = mapped_column(String(64), nullable=False)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)

    # Provenance
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_name: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[Optional[float]] = mapped_column(nullable=True)
    analysis_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    track: Mapped[Track] = relationship(back_populates="attributes")


class MusicAccount(TimestampMixin, Base):
    """A connected provider account for a user."""

    __tablename__ = "music_accounts"
    __table_args__ = (
        UniqueConstraint("provider", "provider_user_id", name="uq_music_account"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    session_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), nullable=True
    )

    tokens: Mapped[list["OAuthToken"]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )
    session: Mapped[Optional["Session"]] = relationship(
        back_populates="music_account"
    )

class Session(TimestampMixin, Base):
    """An anonymous browser session for multi-user isolation.

    Each browser session gets a cryptographically secure random token.
    Only a hash of this token is stored in the database.
    The raw token is held only in the HttpOnly Secure cookie.
    """

    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_session_token_hash"),
        Index("ix_sessions_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    music_account: Mapped[Optional["MusicAccount"]] = relationship(
        back_populates="session", cascade="all, delete-orphan",
        foreign_keys="MusicAccount.session_id"
    )
    library_entries: Mapped[list["ProviderTrack"]] = relationship(
        back_populates="session"
    )


class OAuthToken(TimestampMixin, Base):
    """OAuth credentials for a MusicAccount.

    Never log these. Never commit the database that contains them.
    """

    __tablename__ = "oauth_tokens"
    __table_args__ = (
        UniqueConstraint("account_id", name="uq_oauth_token_account"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("music_accounts.id", ondelete="CASCADE"), nullable=False
    )
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    token_type: Mapped[str] = mapped_column(String(32), nullable=False, default="Bearer")
    scope: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    account: Mapped[MusicAccount] = relationship(back_populates="tokens")


class LegacyClaim(TimestampMixin, Base):
    """A one-time, explicit ownership claim for pre-session AION data.

    The raw token is printed once by the local ``claim-token`` CLI and is
    never stored. Only its SHA-256 hash is persisted. A claim expires and can
    be consumed exactly once.
    """

    __tablename__ = "legacy_claims"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_legacy_claim_token_hash"),
        Index("ix_legacy_claims_expires", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    claimed_by_session_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True
    )


class OAuthAttempt(TimestampMixin, Base):
    """A single OAuth attempt, bound to a browser session.

    Used for the Spotify Authorization Code with PKCE flow. Each attempt
    is cryptographically bound to the session that initiated it, so that
    the callback can only consummate the attempt it originated.

    States are one-time-use and expire after 10 minutes.
    """

    __tablename__ = "oauth_attempts"
    __table_args__ = (
        UniqueConstraint("state", name="uq_oauth_attempt_state"),
        Index("ix_oauth_attempts_session", "session_id"),
        Index("ix_oauth_attempts_expires", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    state: Mapped[str] = mapped_column(String(255), nullable=False)
    code_verifier: Mapped[str] = mapped_column(String(255), nullable=False)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class Playlist(TimestampMixin, Base):
    __tablename__ = "playlists"
    __table_args__ = (
        Index("ix_playlists_provider", "provider", "provider_playlist_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    provider: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    provider_playlist_id: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True
    )
    owner_music_account_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("music_accounts.id", ondelete="SET NULL"), nullable=True
    )

    entries: Mapped[list["PlaylistTrack"]] = relationship(
        back_populates="playlist",
        cascade="all, delete-orphan",
        order_by="PlaylistTrack.position",
    )
    snapshots: Mapped[list["PlaylistSnapshot"]] = relationship(
        back_populates="playlist",
        cascade="all, delete-orphan",
    )


class PlaylistTrack(TimestampMixin, Base):
    __tablename__ = "playlist_tracks"
    __table_args__ = (
        UniqueConstraint(
            "playlist_id", "position", name="uq_playlist_position"
        ),
        Index("ix_playlist_tracks_playlist", "playlist_id"),
        Index("ix_playlist_tracks_track", "track_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    playlist_id: Mapped[int] = mapped_column(
        ForeignKey("playlists.id", ondelete="CASCADE"), nullable=False
    )
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    original_position: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    added_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    playlist: Mapped[Playlist] = relationship(back_populates="entries")
    track: Mapped[Track] = relationship(back_populates="playlist_entries")


class PlaylistSnapshot(TimestampMixin, Base):
    """A reproducible snapshot of a playlist's track sequence."""

    __tablename__ = "playlist_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    playlist_id: Mapped[int] = mapped_column(
        ForeignKey("playlists.id", ondelete="CASCADE"), nullable=False
    )
    provider_snapshot_id: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    track_sequence_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    track_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    playlist: Mapped[Playlist] = relationship(back_populates="snapshots")


class TrackIdentityResolution(TimestampMixin, Base):
    """Auditable record of an identity resolution attempt for a Track.

    M2 focuses on ISRC → MusicBrainz Recording MBID resolution. The same table
    can record other identity sources later without changing the schema.
    """

    __tablename__ = "track_identity_resolutions"
    __table_args__ = (
        UniqueConstraint(
            "track_id", "query_type", "query_value", name="uq_identity_resolution"
        ),
        Index("ix_identity_resolutions_status", "status"),
        Index("ix_identity_resolutions_resolved_at", "resolved_at"),
        Index("ix_identity_resolutions_query_value", "query_value"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )
    query_type: Mapped[str] = mapped_column(String(64), nullable=False)
    query_value: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    matched_identifier: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    confidence: Mapped[Optional[float]] = mapped_column(nullable=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolver_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    track: Mapped[Track] = relationship()


class SavedFlow(TimestampMixin, Base):
    """A persisted Smart Flow sequence generated by the M9 optimizer."""

    __tablename__ = "saved_flows"
    __table_args__ = (
        Index("ix_saved_flows_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    session_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), nullable=True
    )

    # Generation parameters (for reproducibility)
    start_track_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True
    )
    target_track_count: Mapped[int] = mapped_column(Integer, nullable=False)
    energy_shape: Mapped[str] = mapped_column(String(32), nullable=False)
    constraints_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Scoring summary
    overall_sequence_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    average_transition_score: Mapped[Optional[float]] = mapped_column(nullable=True)
    minimum_transition_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Provenance
    optimizer_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    transition_model_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ok")

    tracks: Mapped[list["SavedFlowTrack"]] = relationship(
        back_populates="flow",
        cascade="all, delete-orphan",
        order_by="SavedFlowTrack.position",
    )
    exports: Mapped[list["FlowExport"]] = relationship(
        back_populates="flow",
        cascade="all, delete-orphan",
    )


class SavedFlowTrack(TimestampMixin, Base):
    """A single track in a saved flow, preserving exact order and transition data."""

    __tablename__ = "saved_flow_tracks"
    __table_args__ = (
        UniqueConstraint("flow_id", "position", name="uq_saved_flow_track_position"),
        Index("ix_saved_flow_tracks_flow", "flow_id"),
        Index("ix_saved_flow_tracks_track", "track_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flow_id: Mapped[int] = mapped_column(
        ForeignKey("saved_flows.id", ondelete="CASCADE"), nullable=False
    )
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    # Track metadata snapshot (denormalized for fast export)
    title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    artist: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    bpm: Mapped[Optional[float]] = mapped_column(nullable=True)
    camelot: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    energy: Mapped[Optional[float]] = mapped_column(nullable=True)
    dominant_mood: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    dominant_vibe: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # Transition from previous track
    transition_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    transition_components_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    transition_reasons_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    transition_warnings_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    flow: Mapped[SavedFlow] = relationship(back_populates="tracks")
    track: Mapped[Track] = relationship()


class FlowExport(TimestampMixin, Base):
    """Audit record of a flow export to an external provider."""

    __tablename__ = "flow_exports"
    __table_args__ = (
        Index("ix_flow_exports_flow", "flow_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flow_id: Mapped[int] = mapped_column(
        ForeignKey("saved_flows.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    external_playlist_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    external_playlist_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    external_playlist_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    exported_track_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_track_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_tracks_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="success")
    error_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    flow: Mapped[SavedFlow] = relationship(back_populates="exports")


class PlaylistDraft(TimestampMixin, Base):
    """A manually curated playlist draft, independent of Smart Flow."""

    __tablename__ = "playlist_drafts"
    __table_args__ = (Index("ix_playlist_drafts_created", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    session_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), nullable=True
    )

    tracks: Mapped[list["PlaylistDraftTrack"]] = relationship(
        back_populates="draft", cascade="all, delete-orphan", order_by="PlaylistDraftTrack.position"
    )
    exports: Mapped[list["PlaylistDraftExport"]] = relationship(
        back_populates="draft", cascade="all, delete-orphan"
    )


class PlaylistDraftTrack(TimestampMixin, Base):
    """One canonical track in a manual draft; positions are contiguous."""

    __tablename__ = "playlist_draft_tracks"
    __table_args__ = (
        UniqueConstraint("draft_id", "position", name="uq_playlist_draft_position"),
        UniqueConstraint("draft_id", "track_id", name="uq_playlist_draft_track"),
        Index("ix_playlist_draft_tracks_draft", "draft_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("playlist_drafts.id", ondelete="CASCADE"), nullable=False)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    draft: Mapped[PlaylistDraft] = relationship(back_populates="tracks")
    track: Mapped[Track] = relationship()


class PlaylistDraftExport(TimestampMixin, Base):
    """Audit record for manual draft exports."""

    __tablename__ = "playlist_draft_exports"
    __table_args__ = (Index("ix_playlist_draft_exports_draft", "draft_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("playlist_drafts.id", ondelete="CASCADE"), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    external_playlist_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    external_playlist_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    exported_track_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_track_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_tracks_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="success")
    error_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    draft: Mapped[PlaylistDraft] = relationship(back_populates="exports")
