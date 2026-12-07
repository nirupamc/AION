"""One-off, verified, backup-only snapshot of the production AION SQLite database.

Guarantees:
  * The live database is opened with a read-only SQLite URI. No statement ever
    writes to /data/aion.db. In WAL mode SQLite may create -wal/-shm sidecars
    next to it for a read transaction; those are never deleted by this script.
  * The snapshot is taken with SQLite's online backup API, which restarts the
    copy if a concurrent writer changes the database, so an active API
    container cannot yield a torn snapshot.
  * Exactly one new file is created: /data/backups/aion-<UTC stamp>.db, opened
    with O_CREAT | O_EXCL, so an existing backup is never overwritten.
  * The volume is committed only after integrity, foreign-key, schema and
    revision checks pass on the finished artifact.
  * Only aggregate counts are returned - never row data, never secrets.
    This function mounts no Modal secret.

Usage from the repository root:
    modal run --env production scripts/backup_aion_db.py::backup
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import modal

VOLUME_NAME = "aion-data"
LIVE_DB = Path("/data/aion.db")
BACKUP_DIR = Path("/data/backups")

# A continuously written database would restart the online backup forever.
# Abort (nothing is published) rather than stall the run.
SNAPSHOT_DEADLINE_SECONDS = 300
PAGES_PER_STEP = 256
SIDECARS = ("-wal", "-shm", "-journal")

image = modal.Image.debian_slim(python_version="3.11")
volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=False)
app = modal.App("aion-db-backup")

CORE_TABLES = frozenset(
    {
        "tracks",
        "track_identifiers",
        "provider_tracks",
        "track_attributes",
        "music_accounts",
        "oauth_tokens",
        "playlists",
        "playlist_tracks",
        "playlist_snapshots",
    }
)
AT_0003 = CORE_TABLES | {"track_identity_resolutions"}
AT_0004 = AT_0003 | {"saved_flows", "saved_flow_tracks", "flow_exports"}
AT_0005 = AT_0004 | {"playlist_drafts", "playlist_draft_tracks", "playlist_draft_exports"}

# revision -> tables that must exist, mirroring apps/api/migrations/versions/.
REQUIRED_TABLES: dict[str, frozenset[str]] = {
    "0001_initial": CORE_TABLES,
    "0002_provider_track_display": CORE_TABLES,
    "0003_identity_resolution": AT_0003,
    "0004_saved_flows": AT_0004,
    "0005_manual_playlist_drafts": AT_0005,
}

# Added by 0002_provider_track_display to an existing table.
DISPLAY_COLUMNS = frozenset({"artist_display", "album_name", "release_date", "artwork_url"})

COUNTS = {
    "tracks": "SELECT COUNT(*) FROM tracks",
    "provider_tracks": "SELECT COUNT(*) FROM provider_tracks",
    "track_attributes": "SELECT COUNT(*) FROM track_attributes",
    "enriched_tracks": "SELECT COUNT(DISTINCT track_id) FROM track_attributes",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _precheck_live_db() -> None:
    """Fail closed on states SQLite cannot snapshot safely."""
    if not LIVE_DB.is_file():
        raise RuntimeError(f"live database not found: {LIVE_DB}")
    hot_journal = Path(str(LIVE_DB) + "-journal")
    if hot_journal.is_file():
        raise RuntimeError(
            "a rollback journal sits next to the live database, so a write "
            "transaction is in progress or was interrupted; refusing to snapshot"
        )


def _connect_live_readonly() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{LIVE_DB.as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        # Opening a WAL database read-only creates the -shm/-wal sidecars SQLite
        # needs for a read transaction. The database file itself is never written.
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def _snapshot(raw: Path) -> list[str]:
    """Consistent copy of the live database via SQLite's online backup API."""
    deadline = time.monotonic() + SNAPSHOT_DEADLINE_SECONDS
    timed_out = False

    # On Python 3.11 the progress callback's return value is ignored, so the
    # deadline has to abort by raising; the partial /tmp target is discarded.
    def _progress(_status: int, _remaining: int, _total: int) -> bool:
        nonlocal timed_out
        if time.monotonic() >= deadline:
            timed_out = True
            raise TimeoutError(
                f"online backup did not complete within {SNAPSHOT_DEADLINE_SECONDS}s "
                "(the source kept changing)"
            )
        return True

    try:
        source = _connect_live_readonly()
    except sqlite3.Error as exc:  # e.g. an unreadable hot journal
        raise RuntimeError(f"cannot open the live database read-only: {exc}") from exc

    try:
        with closing(sqlite3.connect(raw, timeout=30)) as destination:
            try:
                source.backup(
                    destination,
                    pages=PAGES_PER_STEP,
                    progress=_progress,
                    sleep=0.1,
                )
            except Exception as exc:
                if timed_out:
                    raise RuntimeError(f"{exc}; nothing was published") from exc
                raise
    finally:
        source.close()

    # Report (do not delete) any sidecars SQLite left next to the live DB.
    return [suffix for suffix in SIDECARS if Path(str(LIVE_DB) + suffix).is_file()]


def _finalize(raw: Path, final: Path) -> None:
    """Fold the copy's WAL and rewrite it as one self-contained file."""
    target = final.as_posix().replace("'", "''")
    with closing(sqlite3.connect(raw, timeout=30)) as conn:
        conn.execute("PRAGMA busy_timeout=30000")
        if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
            conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute(f"VACUUM INTO '{target}'")

    leftovers = [suffix for suffix in SIDECARS if Path(str(final) + suffix).exists()]
    if leftovers:
        raise RuntimeError(f"finalized backup has unexpected sidecars: {leftovers}")


def _verify(path: Path) -> dict:
    """Gate: integrity, foreign keys, alembic revision, schema. Aggregates only."""
    with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=30)) as conn:
        conn.execute("PRAGMA busy_timeout=30000")

        integrity = [row[0] for row in conn.execute("PRAGMA integrity_check")]
        if integrity != ["ok"]:
            raise RuntimeError(f"integrity_check failed: {integrity!r}")

        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"foreign_key_check found {len(violations)} violation(s)")

        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "alembic_version" not in tables:
            raise RuntimeError("alembic_version table missing")

        revisions = [row[0] for row in conn.execute("SELECT version_num FROM alembic_version")]
        if len(revisions) != 1:
            raise RuntimeError(f"expected exactly one alembic revision, found {revisions!r}")
        revision = revisions[0]

        expected = REQUIRED_TABLES.get(revision)
        if expected is None:
            raise RuntimeError(f"unknown alembic revision: {revision!r}")
        missing = sorted(expected - tables)
        if missing:
            raise RuntimeError(f"schema at {revision} is missing tables: {missing}")

        if revision != "0001_initial":  # added by 0002
            columns = {row[1] for row in conn.execute("PRAGMA table_info(provider_tracks)")}
            missing_columns = sorted(DISPLAY_COLUMNS - columns)
            if missing_columns:
                raise RuntimeError(f"provider_tracks missing columns: {missing_columns}")

        return {
            "revision": revision,
            "table_count": len(tables),
            "unexpected_tables": sorted(tables - expected - {"alembic_version", "sqlite_sequence"}),
            "counts": {name: conn.execute(sql).fetchone()[0] for name, sql in COUNTS.items()},
        }


def _publish(source: Path, destination: Path) -> None:
    """Create destination exactly once; never overwrite an existing backup."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "wb") as out, source.open("rb") as src:
        shutil.copyfileobj(src, out, 1 << 20)
        out.flush()
        os.fsync(out.fileno())


@app.function(image=image, volumes={"/data": volume}, timeout=900)
def backup() -> dict:
    # Latest committed state. Must run before anything under /data is opened.
    volume.reload()

    _precheck_live_db()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"aion-{stamp}.db"
    destination = BACKUP_DIR / name
    if destination.exists():
        raise RuntimeError(f"refusing to overwrite existing backup: {destination}")

    with tempfile.TemporaryDirectory(prefix="aion-backup-") as tmp:
        work = Path(tmp)
        raw = work / "snapshot.db"
        candidate = work / name

        live_sidecars = _snapshot(raw)  # consistent even if an API container is writing
        _finalize(raw, candidate)  # self-contained, rollback-journal file
        summary = _verify(candidate)  # nothing reaches /data until this passes
        digest = _sha256(candidate)
        size = candidate.stat().st_size

        try:
            _publish(candidate, destination)
            intact = destination.stat().st_size == size and _sha256(destination) == digest
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        if not intact:
            destination.unlink(missing_ok=True)
            raise RuntimeError("published copy does not match the verified snapshot")

    # All file handles (source, raw, candidate, destination) are closed above.
    volume.commit()  # the only durable change: one already-verified new file
    return {
        "backup_path": str(destination),
        "bytes": size,
        "sha256": digest,
        "live_sidecars_after_snapshot": live_sidecars,
        **summary,
    }
