"""Behavioral tests for the Modal migration safety sequence.

These tests never contact Modal, the ``aion-data`` volume, ``/data/aion.db`` or
the developer's real ``data/aion.db``. Every database used here is created
inside pytest's ``tmp_path``. Modal's volume object and the Alembic upgrade step
are replaced with local fakes where exercising the sequence matters, and one
integration test runs real Alembic migrations against a temporary SQLite file.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config


API_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]

NEW_TABLES = ("playlist_drafts", "playlist_draft_tracks", "playlist_draft_exports", "legacy_claims")
FLOW_TABLES = ("saved_flows", "saved_flow_tracks", "flow_exports")


@pytest.fixture(scope="module")
def modal_app():
    """Import modal_app without creating Modal resources or needing credentials."""
    pytest.importorskip("modal")
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    if str(API_DIR) not in sys.path:
        sys.path.insert(0, str(API_DIR))
    import modal_app as module

    return module


class FakeVolume:
    """Records reload/commit calls; optionally fails the commit."""

    def __init__(self, calls: list[str] | None = None, commit_error: Exception | None = None):
        self.calls = calls if calls is not None else []
        self.commit_error = commit_error

    def reload(self) -> None:
        self.calls.append("reload")

    def commit(self) -> None:
        self.calls.append("commit")
        if self.commit_error is not None:
            raise self.commit_error


def _seed_database(
    db_path: Path,
    *,
    revision: str = "0004_saved_flows",
    tables: tuple[str, ...] = (),
) -> Path:
    """Create a minimal SQLite database with an alembic_version row."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.execute("INSERT INTO alembic_version (version_num) VALUES (?)", (revision,))
        for table in tables:
            conn.execute(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY)')
        conn.commit()
    finally:
        conn.close()
    return db_path


def _fake_upgrade(calls: list[str], *, error: Exception | None = None):
    """Return an upgrade callable that moves a seeded DB from 0004 to 0005."""

    def upgrade(db_path: Path) -> None:
        calls.append("upgrade")
        if error is not None:
            raise error
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                "UPDATE alembic_version SET version_num = '0010_session_library_membership'"
            )
            for table in (*NEW_TABLES, *FLOW_TABLES):
                conn.execute(f'CREATE TABLE IF NOT EXISTS "{table}" (id INTEGER PRIMARY KEY)')
            conn.commit()
        finally:
            conn.close()

    return upgrade


def _revisions(db_path: Path) -> list[str]:
    conn = sqlite3.connect(db_path)
    try:
        return [row[0] for row in conn.execute("SELECT version_num FROM alembic_version")]
    finally:
        conn.close()


def _tables(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        return {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Database target enforcement
# ---------------------------------------------------------------------------


def test_database_url_for_path_is_absolute_sqlite_url(modal_app, tmp_path):
    url = modal_app.database_url_for_path(tmp_path / "aion.db")

    assert url.startswith("sqlite:///")
    assert url.endswith("/aion.db")
    assert "\\" not in url


def test_assert_database_target_rejects_wrong_path(modal_app, tmp_path):
    expected = tmp_path / "expected.db"
    actual = tmp_path / "other.db"

    with pytest.raises(RuntimeError, match="unexpected database path"):
        modal_app.assert_database_target(
            actual, expected, modal_app.database_url_for_path(actual)
        )


def test_assert_database_target_rejects_mismatched_database_url(modal_app, tmp_path):
    db_path = tmp_path / "aion.db"

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        modal_app.assert_database_target(
            db_path,
            db_path,
            modal_app.database_url_for_path(tmp_path / "elsewhere.db"),
        )


def test_assert_database_target_accepts_matching_path_and_url(modal_app, tmp_path):
    db_path = tmp_path / "aion.db"

    modal_app.assert_database_target(
        db_path, db_path, modal_app.database_url_for_path(db_path)
    )


def test_assert_database_target_accepts_mount_alias_url(modal_app, tmp_path):
    """Regression: ``/data/aion.db`` versus its resolved volume path.

    Inside a Modal container ``/data`` is a mount alias, so ``Path.resolve()``
    yields an internal volume path while the Secret still holds
    ``sqlite:////data/aion.db``. Both name the same file, so a canonical-path
    comparison must accept the configured URL even though the strings differ.
    """
    volume_root = tmp_path / "volumes" / "vo-test"
    volume_root.mkdir(parents=True)
    (volume_root / "aion.db").write_bytes(b"")
    alias = tmp_path / "data"
    try:
        alias.symlink_to(volume_root, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable on this platform")

    mounted = alias / "aion.db"
    configured_url = f"sqlite:///{mounted.as_posix()}"

    # The alias is what the Secret holds; the resolved form is what Alembic gets.
    assert configured_url != modal_app.database_url_for_path(mounted)

    modal_app.assert_database_target(mounted, mounted, configured_url)


def test_assert_database_target_accepts_relative_path_segments(modal_app, tmp_path):
    """A URL containing ``.``/``..`` segments targets the same file."""
    db_path = tmp_path / "aion.db"

    for url in (
        f"sqlite:///{tmp_path.as_posix()}/./aion.db",
        f"sqlite:///{tmp_path.as_posix()}/nested/../aion.db",
    ):
        assert url != modal_app.database_url_for_path(db_path)
        modal_app.assert_database_target(db_path, db_path, url)


def test_assert_database_target_accepts_relative_sqlite_url(modal_app, tmp_path, monkeypatch):
    """``sqlite:///aion.db`` is resolved against the working directory."""
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "aion.db"

    modal_app.assert_database_target(db_path, db_path, "sqlite:///aion.db")


def test_assert_database_target_rejects_different_file_url(modal_app, tmp_path):
    db_path = tmp_path / "aion.db"
    other = tmp_path / "other.db"

    with pytest.raises(RuntimeError, match="does not target the expected database file"):
        modal_app.assert_database_target(db_path, db_path, f"sqlite:///{other.as_posix()}")


@pytest.mark.parametrize(
    "database_url",
    [
        "postgresql://user:pass@localhost:5432/aion",
        "sqlite:///:memory:",
        "sqlite://",
        "sqlite:///",
        "",
        "   ",
        "file:/data/aion.db",
    ],
)
def test_assert_database_target_rejects_unsupported_url(modal_app, tmp_path, database_url):
    db_path = tmp_path / "aion.db"

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        modal_app.assert_database_target(db_path, db_path, database_url)


def test_sqlite_path_from_url_parsing(modal_app):
    assert modal_app.sqlite_path_from_url("sqlite:////data/aion.db") == Path("/data/aion.db")
    assert modal_app.sqlite_path_from_url("sqlite:////data/aion.db?timeout=5") == Path(
        "/data/aion.db"
    )
    assert modal_app.sqlite_path_from_url("postgresql://host/aion") is None
    assert modal_app.sqlite_path_from_url("sqlite:///:memory:") is None
    assert modal_app.sqlite_path_from_url("") is None


# ---------------------------------------------------------------------------
# Failure paths in the safety sequence
# ---------------------------------------------------------------------------


def test_missing_database_rejected(modal_app, tmp_path):
    db_path = tmp_path / "missing.db"
    backup_path = tmp_path / "backup.db"
    volume = FakeVolume()

    with pytest.raises(RuntimeError, match="does not exist"):
        modal_app.run_safe_migration(
            db_path,
            volume=volume,
            backup_path=backup_path,
            alembic_upgrade=_fake_upgrade([]),
        )

    assert volume.calls == ["reload"]
    assert not backup_path.exists()


def test_integrity_failure_rejected(modal_app, tmp_path):
    db_path = tmp_path / "corrupt.db"
    db_path.write_bytes(b"this is definitely not a sqlite database" * 20)
    volume = FakeVolume()

    with pytest.raises(RuntimeError, match="integrity"):
        modal_app.run_safe_migration(
            db_path,
            volume=volume,
            backup_path=tmp_path / "backup.db",
            alembic_upgrade=_fake_upgrade([]),
        )


def test_unexpected_revision_rejected(modal_app, tmp_path):
    db_path = _seed_database(tmp_path / "aion.db", revision="0003_identity_resolution")
    volume = FakeVolume()
    calls: list[str] = []

    with pytest.raises(RuntimeError, match="expected exactly"):
        modal_app.run_safe_migration(
            db_path,
            volume=volume,
            backup_path=tmp_path / "backup.db",
            alembic_upgrade=_fake_upgrade(calls),
        )

    assert "upgrade" not in calls
    assert "commit" not in volume.calls


def test_multiple_recorded_revisions_rejected(modal_app, tmp_path):
    db_path = _seed_database(tmp_path / "aion.db")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO alembic_version (version_num) VALUES ('0003_identity_resolution')"
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(RuntimeError, match="expected exactly"):
        modal_app.run_safe_migration(
            db_path,
            volume=FakeVolume(),
            backup_path=tmp_path / "backup.db",
            alembic_upgrade=_fake_upgrade([]),
        )


def test_missing_alembic_version_table_rejected(modal_app, tmp_path):
    db_path = tmp_path / "no_version.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE tracks (id INTEGER PRIMARY KEY)")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(RuntimeError, match="alembic_version"):
        modal_app.run_safe_migration(
            db_path,
            volume=FakeVolume(),
            backup_path=tmp_path / "backup.db",
            alembic_upgrade=_fake_upgrade([]),
        )


def test_missing_new_tables_rejected(modal_app, tmp_path):
    db_path = _seed_database(tmp_path / "aion.db", tables=FLOW_TABLES)
    volume = FakeVolume()

    with pytest.raises(RuntimeError, match="missing expected tables"):
        modal_app.run_safe_migration(
            db_path,
            volume=volume,
            backup_path=tmp_path / "backup.db",
            alembic_upgrade=lambda _path: None,
            expected_before="0004_saved_flows",
            expected_after="0004_saved_flows",
            new_tables=("playlist_drafts",),
            existing_table_names=FLOW_TABLES,
        )

    assert "commit" not in volume.calls


def test_missing_existing_flow_tables_rejected(modal_app, tmp_path):
    db_path = _seed_database(tmp_path / "aion.db", tables=NEW_TABLES)
    volume = FakeVolume()

    with pytest.raises(RuntimeError, match="saved_flows"):
        modal_app.run_safe_migration(
            db_path,
            volume=volume,
            backup_path=tmp_path / "backup.db",
            alembic_upgrade=lambda _path: None,
            expected_before="0004_saved_flows",
            expected_after="0004_saved_flows",
        )

    assert "commit" not in volume.calls


class _FakeCheckpointConnection:
    def __init__(self, row):
        self._row = row

    def execute(self, _statement):
        return self

    def fetchone(self):
        return self._row


def test_wal_checkpoint_busy_failure(modal_app):
    with pytest.raises(RuntimeError, match="busy"):
        modal_app.checkpoint_wal(_FakeCheckpointConnection((1, 42, 7)))


def test_wal_checkpoint_success_returns_full_result(modal_app):
    assert modal_app.checkpoint_wal(_FakeCheckpointConnection((0, 0, 0))) == (0, 0, 0)


def test_volume_commit_failure_raises(modal_app, tmp_path):
    db_path = _seed_database(tmp_path / "aion.db", tables=FLOW_TABLES)
    calls: list[str] = []
    volume = FakeVolume(commit_error=OSError("volume unavailable"))

    with pytest.raises(RuntimeError, match="commit failed"):
        modal_app.run_safe_migration(
            db_path,
            volume=volume,
            backup_path=tmp_path / "backup.db",
            alembic_upgrade=_fake_upgrade(calls),
        )

    assert calls == ["upgrade"]
    assert volume.calls == ["reload", "commit"]


# ---------------------------------------------------------------------------
# Ordering and failure propagation
# ---------------------------------------------------------------------------


def test_steps_run_in_required_order(modal_app, tmp_path):
    db_path = _seed_database(tmp_path / "aion.db", tables=FLOW_TABLES)
    backup_path = tmp_path / "aion.db.backup-test.db"
    order: list[str] = []
    volume = FakeVolume(order)

    def upgrade(path: Path) -> None:
        order.append("upgrade")
        assert backup_path.exists(), "backup must exist before upgrading"
        _fake_upgrade([])(path)

    result = modal_app.run_safe_migration(
        db_path,
        volume=volume,
        backup_path=backup_path,
        alembic_upgrade=upgrade,
    )

    assert order == ["reload", "upgrade", "commit"]
    assert result == backup_path
    assert _revisions(db_path) == ["0010_session_library_membership"]
    assert set(NEW_TABLES) <= _tables(db_path)
    assert set(FLOW_TABLES) <= _tables(db_path)


def test_backup_is_a_valid_database_at_pre_migration_revision(modal_app, tmp_path):
    db_path = _seed_database(tmp_path / "aion.db", tables=FLOW_TABLES)
    backup_path = tmp_path / "aion.db.backup-test.db"

    modal_app.run_safe_migration(
        db_path,
        volume=FakeVolume(),
        backup_path=backup_path,
        alembic_upgrade=_fake_upgrade([]),
    )

    assert _revisions(backup_path) == ["0004_saved_flows"]


def test_upgrade_failure_propagates_and_skips_commit(modal_app, tmp_path):
    db_path = _seed_database(tmp_path / "aion.db", tables=FLOW_TABLES)
    calls: list[str] = []
    volume = FakeVolume()

    with pytest.raises(RuntimeError, match="alembic upgrade head failed"):
        modal_app.run_safe_migration(
            db_path,
            volume=volume,
            backup_path=tmp_path / "backup.db",
            alembic_upgrade=_fake_upgrade(
                calls, error=RuntimeError("alembic upgrade head failed: boom")
            ),
        )

    assert calls == ["upgrade"]
    assert "commit" not in volume.calls
    assert _revisions(db_path) == ["0004_saved_flows"]


def test_run_alembic_upgrade_overrides_both_database_urls(modal_app, tmp_path, monkeypatch):
    """The verified file always wins over ambient settings or Secret values."""
    db_path = tmp_path / "aion.db"
    captured = {}

    def fake_run(*_args, **kwargs):
        captured.update(kwargs["env"])
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

    monkeypatch.setenv("DATABASE_URL", "sqlite:////data/aion.db")
    monkeypatch.setattr(modal_app.subprocess, "run", fake_run)

    modal_app.run_alembic_upgrade(db_path, app_dir=str(API_DIR))

    expected = modal_app.database_url_for_path(db_path)
    assert captured["AION_MIGRATION_DATABASE_URL"] == expected
    assert captured["DATABASE_URL"] == expected


def test_run_alembic_upgrade_wraps_subprocess_failure(modal_app, tmp_path, monkeypatch):
    def fail(*_args, **_kwargs):
        raise subprocess.CalledProcessError(
            returncode=1, cmd=["alembic"], stderr="migration blew up"
        )

    monkeypatch.setattr(modal_app.subprocess, "run", fail)

    with pytest.raises(RuntimeError, match="migration blew up"):
        modal_app.run_alembic_upgrade(tmp_path / "aion.db")


# ---------------------------------------------------------------------------
# Real Alembic integration on a temporary database
# ---------------------------------------------------------------------------


def _alembic_config() -> Config:
    config = Config(str(API_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(API_DIR / "migrations"))
    return config


def test_alembic_migrates_0004_to_0005_on_temporary_database(modal_app, tmp_path, monkeypatch):
    db_path = tmp_path / "migration-integration.db"
    # env.py prefers this explicit override, so only the temporary DB is touched.
    monkeypatch.setenv(
        "AION_MIGRATION_DATABASE_URL", modal_app.database_url_for_path(db_path)
    )

    command.upgrade(_alembic_config(), "0004_saved_flows")

    assert db_path.parent == tmp_path
    assert _revisions(db_path) == ["0004_saved_flows"]
    assert set(FLOW_TABLES) <= _tables(db_path)
    assert not (set(NEW_TABLES) & _tables(db_path))

    command.upgrade(_alembic_config(), "head")

    assert _revisions(db_path) == ["0010_session_library_membership"]
    assert set(NEW_TABLES) <= _tables(db_path)
    assert set(FLOW_TABLES) <= _tables(db_path)
    assert db_path.parent == tmp_path


def test_sequence_succeeds_against_real_alembic(modal_app, tmp_path, monkeypatch):
    db_path = tmp_path / "sequence-integration.db"
    monkeypatch.setenv(
        "AION_MIGRATION_DATABASE_URL", modal_app.database_url_for_path(db_path)
    )
    command.upgrade(_alembic_config(), "0004_saved_flows")
    backup_path = tmp_path / "sequence-integration.db.backup.db"
    volume = FakeVolume()

    modal_app.run_safe_migration(
        db_path,
        volume=volume,
        backup_path=backup_path,
        alembic_upgrade=lambda path: modal_app.run_alembic_upgrade(path, app_dir=str(API_DIR)),
    )

    assert volume.calls == ["reload", "commit"]
    assert _revisions(db_path) == ["0010_session_library_membership"]
    assert set(NEW_TABLES) <= _tables(db_path)
    assert _revisions(backup_path) == ["0004_saved_flows"]
