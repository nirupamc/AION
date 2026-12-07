"""Modal deployment wrapper for the existing AION FastAPI application.

This file intentionally defines no API routes. It packages and serves the
existing ``apps/api/app/main.py`` application through Modal's ASGI support.
Production configuration is supplied by the ``aion-production`` Modal Secret.

Migration safety / operator preconditions
-----------------------------------------
``migrate()`` is never invoked at API startup. Before running it an operator
**must**:

1. Stop the API deployment (``modal app stop`` or scale it to zero).
2. Confirm there are no active API containers or other writers to the
   ``aion-data`` volume.
3. Invoke ``modal run --env production modal_app.py::migrate``.
4. Restart the API only after the migration reports success.

``max_containers=1`` only limits this function; it does **not** prevent the API
function (or any other Modal function) from writing to the same SQLite file on
the shared volume. SQLite ``PRAGMA`` checks are sanity checks, not a distributed
lock, and they cannot prove exclusivity. Only stopping writers provides that.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

import modal


APP_DIR = "/root/apps/api"
DATA_DIR = "/data"
DATABASE_PATH = Path(DATA_DIR) / "aion.db"
ALEMBIC_INI = f"{APP_DIR}/alembic.ini"

# The revision the production volume must currently be on, and the revision the
# upgrade must land on. These are database revisions, not migration script heads.
PRE_MIGRATION_REVISION = "0004_saved_flows"
POST_MIGRATION_REVISION = "0010_session_library_membership"

NEW_PLAYLIST_TABLES = (
    "playlist_drafts",
    "playlist_draft_tracks",
    "playlist_draft_exports",
)
EXISTING_FLOW_TABLES = (
    "saved_flows",
    "saved_flow_tracks",
    "flow_exports",
)

# Set for the Alembic subprocess so migrations/env.py targets exactly the file
# this function validated. Read by migrations/env.py, not by app settings.
MIGRATION_URL_ENV_VAR = "AION_MIGRATION_DATABASE_URL"

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install_from_pyproject("apps/api/pyproject.toml")
    .add_local_dir(
        "apps/api",
        remote_path=APP_DIR,
        copy=True,
        ignore=[
            "**/__pycache__",
            "**/.pytest_cache",
            "**/*.pyc",
            "**/.env",
            "**/.env.*",
            "**/.mypy_cache",
            "**/.ruff_cache",
            "**/.coverage",
            "**/htmlcov",
        ],
    )
)

app = modal.App("aion-api")
data_volume = modal.Volume.from_name("aion-data", create_if_missing=True)
production_secret = modal.Secret.from_name("aion-production")


# Enrichment entrypoint configuration.
ENRICH_DEFAULT_LIMIT = 25
ENRICH_TIMEOUT_SECONDS = 1800
ENRICH_MAX_CONTAINERS = 1


@app.function(
    image=image,
    secrets=[production_secret],
    volumes={"/data": data_volume},
    # SQLite is retained for this deployment; keep a single API container to
    # avoid concurrent writers across containers sharing the Volume.
    max_containers=1,
    timeout=120,
)
@modal.asgi_app()
def fastapi_app():
    """Return the existing FastAPI application (import path: app.main:app)."""
    sys.path.insert(0, APP_DIR)
    from app.main import app as application

    return application


# ---------------------------------------------------------------------------
# Migration safety primitives (plain functions so they can be tested locally)
# ---------------------------------------------------------------------------


def database_url_for_path(db_path: Path) -> str:
    """Return the absolute SQLite URL for ``db_path``."""
    return f"sqlite:///{Path(db_path).resolve().as_posix()}"


SQLITE_URL_PREFIX = "sqlite:///"


def sqlite_path_from_url(database_url: str) -> Path | None:
    """Return the file a file-based SQLite URL points at, else ``None``.

    ``None`` is returned for non-SQLite URLs, in-memory databases and URLs
    without a file component, so callers can fail closed instead of guessing.
    """
    if not isinstance(database_url, str):
        return None
    url = database_url.strip()
    if not url.startswith(SQLITE_URL_PREFIX):
        return None
    file_part = url[len(SQLITE_URL_PREFIX):].split("?", 1)[0]
    if file_part in ("", ":memory:"):
        return None
    return Path(file_part)


def utc_timestamp() -> str:
    """Return a filename-safe UTC timestamp, e.g. ``20260101T010203Z``."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def assert_database_target(
    db_path: Path, expected_path: Path, database_url: str
) -> None:
    """Fail closed unless both the file and the configured URL are expected.

    ``migrations/env.py`` overrides ``sqlalchemy.url`` from application
    settings, so validating the file path alone is not enough to know which
    database Alembic will upgrade.

    The configured URL is compared by canonical filesystem path rather than as
    a string: inside a Modal container ``/data`` is a mount alias, so
    ``Path("/data/aion.db").resolve()`` yields an internal volume path while
    the Secret still holds ``sqlite:////data/aion.db``. Both name the same
    file, and a string comparison would reject a correct configuration.
    """
    resolved = Path(db_path).resolve()
    expected = Path(expected_path).resolve()
    if resolved != expected:
        raise RuntimeError(
            f"Refusing to migrate unexpected database path: {resolved} "
            f"(expected {expected})"
        )
    expected_url = database_url_for_path(expected)
    configured = sqlite_path_from_url(database_url)
    if configured is None or configured.resolve() != expected:
        raise RuntimeError(
            "Refusing to migrate: configured DATABASE_URL does not target the "
            f"expected database file ({expected_url}); got {database_url!r}. "
            f"DATABASE_URL must be a file-based sqlite URL for {expected}."
        )


def open_database(db_path: Path) -> sqlite3.Connection:
    """Open an existing SQLite database read/write; never create a new file."""
    db_path = Path(db_path)
    if not db_path.is_file():
        raise RuntimeError(f"Database file does not exist: {db_path}")
    return sqlite3.connect(str(db_path))


def require_integrity_ok(conn: sqlite3.Connection, label: str) -> None:
    """Require ``PRAGMA integrity_check`` to return exactly ``ok``."""
    try:
        rows = [row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()]
    except sqlite3.Error as exc:
        raise RuntimeError(
            f"{label} could not be integrity-checked: {exc}"
        ) from exc
    if rows != ["ok"]:
        raise RuntimeError(f"{label} failed SQLite integrity_check: {rows!r}")


def applied_revisions(conn: sqlite3.Connection) -> list[str]:
    """Return the revisions recorded in ``alembic_version``."""
    try:
        rows = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    except sqlite3.Error as exc:
        raise RuntimeError(
            "Database has no readable alembic_version table; refusing to migrate"
        ) from exc
    return [str(row[0]) for row in rows]


def require_revision(conn: sqlite3.Connection, expected: str, label: str) -> None:
    """Require the database to record exactly one applied revision."""
    revisions = applied_revisions(conn)
    if revisions != [expected]:
        raise RuntimeError(
            f"{label} is at revision(s) {revisions!r}; expected exactly "
            f"[{expected!r}]. Refusing to migrate."
        )


def existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def require_tables(
    conn: sqlite3.Connection, tables: Sequence[str], label: str
) -> None:
    """Require every named table to exist."""
    present = existing_tables(conn)
    missing = sorted(set(tables) - present)
    if missing:
        raise RuntimeError(f"{label} is missing expected tables: {missing!r}")


def checkpoint_wal(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """Run ``PRAGMA wal_checkpoint(TRUNCATE)`` and fail if it was busy.

    SQLite returns ``(busy, log_frames, checkpointed_frames)``. A non-zero
    ``busy`` means the checkpoint did not complete, which must not be reported
    as success.
    """
    executor = getattr(conn, "exec_driver_sql", None)
    if callable(executor):
        result = executor("PRAGMA wal_checkpoint(TRUNCATE)")
    else:
        result = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    row = result.fetchone()
    if row is None or len(row) != 3:
        raise RuntimeError(f"Unexpected WAL checkpoint result: {row!r}")
    busy, log_frames, checkpointed = (int(value) for value in row)
    if busy != 0:
        raise RuntimeError(
            "WAL checkpoint was busy "
            f"(busy={busy}, log_frames={log_frames}, "
            f"checkpointed={checkpointed}); another connection is using the "
            "database. Stop all writers and retry."
        )
    return busy, log_frames, checkpointed


def backup_database(db_path: Path, backup_path: Path) -> Path:
    """Copy the database with SQLite's backup API and verify the copy.

    A raw filesystem copy of a WAL-backed database can capture an inconsistent
    state, so the online backup API is used instead. The backup is opened and
    integrity-checked before it is trusted.
    """
    db_path = Path(db_path)
    backup_path = Path(backup_path)
    if backup_path.exists():
        raise RuntimeError(f"Refusing to overwrite existing backup: {backup_path}")
    backup_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(open_database(db_path)) as source:
        with closing(sqlite3.connect(str(backup_path))) as destination:
            source.backup(destination)

    with closing(sqlite3.connect(str(backup_path))) as verify:
        require_integrity_ok(verify, f"Backup {backup_path}")
        if not applied_revisions(verify):
            raise RuntimeError(f"Backup {backup_path} has no applied revision")
    return backup_path


def run_alembic_upgrade(db_path: Path, *, app_dir: str = APP_DIR) -> None:
    """Run ``alembic upgrade head`` against exactly ``db_path``.

    ``migrations/env.py`` prefers ``AION_MIGRATION_DATABASE_URL`` when it is
    set, so the subprocess is pointed at the verified file rather than whatever
    the ambient ``DATABASE_URL`` happens to be. ``DATABASE_URL`` is also set so
    application settings agree with the target during the upgrade.
    """
    url = database_url_for_path(db_path)
    env = dict(os.environ)
    env[MIGRATION_URL_ENV_VAR] = url
    env["DATABASE_URL"] = url
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                os.path.join(app_dir, "alembic.ini"),
                "upgrade",
                "head",
            ],
            cwd=app_dir,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(
            f"alembic upgrade head failed with exit code {exc.returncode}\n"
            f"{detail[-4000:]}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"Could not execute alembic: {exc}") from exc
    # Keep the successful output available for the Modal log.
    if completed.stdout:
        print(completed.stdout)


def run_safe_migration(
    db_path: Path,
    *,
    volume,
    backup_path: Path,
    alembic_upgrade: Callable[[Path], None] | None = None,
    expected_db_path: Path | None = None,
    database_url: str | None = None,
    expected_before: str = PRE_MIGRATION_REVISION,
    expected_after: str = POST_MIGRATION_REVISION,
    new_tables: Sequence[str] = NEW_PLAYLIST_TABLES,
    existing_table_names: Sequence[str] = EXISTING_FLOW_TABLES,
) -> Path:
    """Run the ordered, verified migration sequence; return the backup path.

    The order is fixed and every step must pass before the next begins:
    volume reload, target validation, existence, integrity, pre-migration
    revision, backup, upgrade, post-migration revision, table checks, WAL
    checkpoint, volume commit.
    """
    db_path = Path(db_path)
    upgrade = alembic_upgrade or run_alembic_upgrade

    # 1. Pick up the latest volume state before touching the database.
    volume.reload()

    # 2. Prove both the file and the URL Alembic will use are the expected ones.
    if expected_db_path is not None:
        assert_database_target(
            db_path,
            expected_db_path,
            database_url if database_url is not None else database_url_for_path(db_path),
        )

    # 3. The database must already exist; never migrate a fresh empty file.
    if not db_path.is_file():
        raise RuntimeError(f"Database file does not exist: {db_path}")

    # 4-5. Verify the current database is healthy and on the expected revision.
    with closing(open_database(db_path)) as conn:
        require_integrity_ok(conn, "Pre-migration database")
        require_revision(conn, expected_before, "Pre-migration database")

    # 6. Take a verified online backup before changing anything.
    backup = backup_database(db_path, backup_path)

    # 7. Upgrade. Failures propagate and stop the sequence.
    upgrade(db_path)

    # 8-11. Verify revision, tables and checkpoint the WAL.
    with closing(open_database(db_path)) as conn:
        require_revision(conn, expected_after, "Post-migration database")
        require_tables(conn, new_tables, "Post-migration database")
        require_tables(conn, existing_table_names, "Post-migration database")
        checkpoint_wal(conn)

    # 12. Only publish the new volume state after everything above succeeded.
    try:
        volume.commit()
    except Exception as exc:  # noqa: BLE001 - re-raised as an explicit failure
        raise RuntimeError(
            f"Migration verifications passed but the Modal Volume commit failed: {exc}"
        ) from exc

    return backup


# ---------------------------------------------------------------------------
# Enrichment helpers
# ---------------------------------------------------------------------------


def _enrich_batch(
    source,
    limit=ENRICH_DEFAULT_LIMIT,
    force=False,
    volume=None,
):
    """Run one bounded enrichment batch against the production database.

    This is the single Modal-side implementation; it delegates all lookup and
    persistence logic to ``app.enrichment.runner.run_enrichment_batch``.
    """
    import asyncio
    import sys

    # Validate before touching the volume or the database.
    if (
        source is None
        or (isinstance(source, str) and not source.strip())
        or (not isinstance(source, str) and not str(source).strip())
    ):
        raise ValueError("source is required")

    sys.path.insert(0, APP_DIR)
    import app.db as app_db
    from app.enrichment.runner import (
        normalize_limit,
        normalize_source_name,
        run_enrichment_batch,
    )

    source_name = normalize_source_name(source)
    batch_limit = normalize_limit(limit)
    force = bool(force)

    if volume is None:
        volume = data_volume

    # 1. Pick up the latest volume state before any database access.
    volume.reload()

    # 2. Obtain the engine using the project's existing DB conventions.
    engine = app_db.get_engine()

    runner_error = None
    runner_result = None
    try:
        raw = run_enrichment_batch(
            source_name=source_name,
            limit=batch_limit,
            force=force,
        )
        if asyncio.iscoroutine(raw):
            runner_result = asyncio.run(raw)
        else:
            runner_result = raw
    except Exception as exc:  # noqa: BLE001 - preserved and reported below
        runner_error = exc

    # 3. WAL checkpoint, then dispose, then commit. Each is attempted once.
    checkpoint_error = None
    try:
        with engine.connect() as conn:
            checkpoint_wal(conn)
    except Exception as exc:  # noqa: BLE001 - reported below
        checkpoint_error = exc

    dispose_error = None
    try:
        engine.dispose()
    except Exception as exc:  # noqa: BLE001 - reported below
        dispose_error = exc

    commit_error = None
    try:
        volume.commit()
    except Exception as exc:  # noqa: BLE001 - re-raised as an explicit failure
        commit_error = RuntimeError(f"Volume commit failed: {exc}")

    # 4. Decide what to raise, preserving the original runner error when possible.
    if commit_error is not None:
        message = str(commit_error)
        if runner_error is not None:
            message = f"{message}; original runner error: {runner_error}"
        if checkpoint_error is not None:
            message = f"{message}; checkpoint error: {checkpoint_error}"
        if dispose_error is not None:
            message = f"{message}; disposal error: {dispose_error}"
        raise RuntimeError(message)

    if checkpoint_error is not None:
        message = f"SQLite WAL checkpoint failed: {checkpoint_error}"
        if runner_error is not None:
            message = f"{message}; original runner error: {runner_error}"
        if dispose_error is not None:
            message = f"{message}; disposal error: {dispose_error}"
        raise RuntimeError(message)

    if dispose_error is not None:
        message = f"Engine disposal failed: {dispose_error}"
        if runner_error is not None:
            message = f"{message}; original runner error: {runner_error}"
        raise RuntimeError(message)

    if runner_error is not None:
        raise runner_error

    # 5. Success: return the runner summary plus the commit flag.
    output = {}
    if isinstance(runner_result, dict):
        output.update(runner_result)
    else:
        output["result"] = runner_result
    output["volume_committed"] = True
    output.setdefault("status", "ok")
    return output


# ---------------------------------------------------------------------------
# Modal enrichment entrypoint
# ---------------------------------------------------------------------------


@app.function(
    image=image,
    secrets=[production_secret],
    volumes={"/data": data_volume},
    max_containers=ENRICH_MAX_CONTAINERS,
    timeout=ENRICH_TIMEOUT_SECONDS,
)
def enrich(
    source: str,
    limit: int = ENRICH_DEFAULT_LIMIT,
    force: bool = False,
) -> dict:
    """Run a bounded enrichment batch; never runs during API startup."""
    return _enrich_batch(source=source, limit=limit, force=force, volume=data_volume)


# ---------------------------------------------------------------------------
# Explicitly invoked migration entrypoint
# ---------------------------------------------------------------------------


@app.function(
    image=image,
    secrets=[production_secret],
    volumes={"/data": data_volume},
    # Bounds concurrent invocations of *this* function only. It does not stop
    # the API function from writing to the same database; see module docstring.
    max_containers=1,
    timeout=600,
)
def migrate() -> str:
    """Apply and verify Alembic migrations; never runs during API startup.

    Aborts, without committing the volume, unless the target is exactly
    ``/data/aion.db``, the database is healthy and at ``0004_saved_flows``, the
    backup verifies, the upgrade lands on ``0005_manual_playlist_drafts``, all
    new and existing tables are present, and the WAL checkpoint completes.

    Operator precondition: stop the API deployment and confirm there are no
    other writers to the ``aion-data`` volume before invoking this function.
    """
    sys.path.insert(0, APP_DIR)
    from app.core.config import settings

    db_path = DATABASE_PATH
    backup_path = Path(DATA_DIR) / f"aion.db.backup-{utc_timestamp()}.db"

    backup = run_safe_migration(
        db_path,
        volume=data_volume,
        backup_path=backup_path,
        alembic_upgrade=run_alembic_upgrade,
        expected_db_path=DATABASE_PATH,
        database_url=settings.database_url,
    )
    return (
        f"Migrated {db_path} from {PRE_MIGRATION_REVISION} to "
        f"{POST_MIGRATION_REVISION}; backup={backup.name}"
    )
