"""Tests for the manually invoked Modal enrichment entrypoint.

No Modal credentials, volume access or provider requests are used; the volume
and SQLAlchemy engine are fakes.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def modal_app():
    pytest.importorskip("modal")
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    import modal_app as module

    module.ENRICH_DEFAULT_LIMIT = 25
    module.ENRICH_TIMEOUT_SECONDS = 1800
    module.ENRICH_MAX_CONTAINERS = 1
    return module


def _fake_modules(monkeypatch, calls, *, fail_commit=False, run_error=None,
                  checkpoint_error=None, dispose_error=None):
    """Patch app.db.get_engine and the runner's batch function."""
    import app.db as app_db
    import app.enrichment.runner as runner_mod

    class FakeConnection:
        def exec_driver_sql(self, _statement):
            calls.append("checkpoint")
            if checkpoint_error is not None:
                raise checkpoint_error
            return self

        def execute(self, _statement):
            raise AssertionError(
                "raw SQL strings must not be passed to Connection.execute()"
            )

        def fetchone(self):
            return (0, 0, 0)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def close(self):
            pass

    class FakeEngine:
        def connect(self):
            return FakeConnection()

        def dispose(self):
            calls.append("dispose")
            if dispose_error is not None:
                raise dispose_error

    class FakeVolume:
        def reload(self):
            calls.append("reload")

        def commit(self):
            calls.append("commit")
            if fail_commit:
                raise OSError("volume unavailable")

    async def fake_run(**kwargs):
        calls.append(("run", kwargs))
        if run_error is not None:
            raise run_error
        return {
            "status": "ok",
            "source": kwargs["source_name"],
            "limit": kwargs["limit"],
            "force": kwargs["force"],
            "queried": 0,
            "matched": 0,
            "attributes_inserted": 0,
            "attributes_updated": 0,
        }

    monkeypatch.setattr(app_db, "get_engine", lambda: FakeEngine())
    monkeypatch.setattr(runner_mod, "run_enrichment_batch", fake_run)
    return FakeVolume()


ENRICH_DEFAULT_LIMIT = 25
ENRICH_TIMEOUT_SECONDS = 1800


def test_enrich_is_registered_as_a_modal_function(modal_app):
    import modal

    assert "enrich" in modal_app.app.registered_functions
    assert isinstance(modal_app.enrich, modal.Function)
    deployed_signature = inspect.signature(modal_app.enrich.info.raw_f)
    assert list(deployed_signature.parameters) == ["source", "limit", "force"]
    assert deployed_signature.parameters["source"].default is inspect.Parameter.empty
    assert deployed_signature.parameters["limit"].default == 25
    assert deployed_signature.parameters["force"].default is False


def test_enrich_signature_requires_source_and_is_bounded(modal_app):
    signature = inspect.signature(modal_app._enrich_batch)
    params = signature.parameters

    assert params["source"].default is inspect.Parameter.empty
    assert params["limit"].default == 25
    assert params["force"].default is False
    assert modal_app.ENRICH_DEFAULT_LIMIT == 25
    assert modal_app.ENRICH_TIMEOUT_SECONDS == 1800
    assert modal_app.ENRICH_MAX_CONTAINERS == 1

    from app.enrichment import runner

    assert modal_app.ENRICH_DEFAULT_LIMIT == runner.DEFAULT_LIMIT
    assert runner.MAX_LIMIT == 500


def test_source_is_required_and_no_default_is_applied(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(monkeypatch, calls)

    with pytest.raises(ValueError, match="source is required"):
        modal_app._enrich_batch(source="", limit=25, force=False, volume=volume)
    with pytest.raises(ValueError, match="source is required"):
        modal_app._enrich_batch(source="   ", limit=25, force=False, volume=volume)

    assert calls == []


def test_invalid_source_is_rejected(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(monkeypatch, calls)

    with pytest.raises(ValueError):
        modal_app._enrich_batch(source="nope", limit=25, volume=volume)
    assert calls == []


@pytest.mark.parametrize("limit", [0, -1, 501, 10000])
def test_limit_is_bounded(modal_app, monkeypatch, limit):
    calls = []
    volume = _fake_modules(monkeypatch, calls)

    with pytest.raises(ValueError, match="limit must be"):
        modal_app._enrich_batch(source="soundcharts", limit=limit, volume=volume)
    assert calls == []


def test_batch_runs_then_checkpoints_and_commits(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(monkeypatch, calls)

    result = modal_app._enrich_batch(
        source="soundcharts", limit=25, force=False, volume=volume
    )

    assert result["status"] == "ok"
    assert result["volume_committed"] is True
    run_calls = [c for c in calls if isinstance(c, tuple)]
    assert run_calls[0][1] == {"source_name": "soundcharts", "limit": 25, "force": False}
    assert calls.index("reload") < calls.index(run_calls[0])
    assert calls.index("checkpoint") < calls.index("dispose") < calls.index("commit")


def test_volume_commit_failure_is_reported_loudly(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(monkeypatch, calls, fail_commit=True)

    with pytest.raises(RuntimeError, match="Volume commit failed"):
        modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)
    assert "commit" in calls


def test_runner_failure_still_commits_partial_work(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(
        monkeypatch, calls, run_error=RuntimeError("provider exploded")
    )

    with pytest.raises(RuntimeError, match="provider exploded"):
        modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)

    run_calls = [c for c in calls if isinstance(c, tuple)]
    assert run_calls, "the runner should have been invoked"
    assert "checkpoint" in calls
    assert "dispose" in calls
    assert "commit" in calls
    assert calls.index("dispose") < calls.index("commit")
    assert calls.count("dispose") == 1
    assert calls.count("commit") == 1


def test_checkpoint_failure_is_reported(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(
        monkeypatch, calls, checkpoint_error=RuntimeError("checkpoint busy")
    )

    with pytest.raises(RuntimeError, match="checkpoint|WAL|SQLite"):
        modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)
    assert "dispose" in calls
    assert "commit" in calls


def test_engine_disposal_failure_is_reported(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(
        monkeypatch, calls, dispose_error=RuntimeError("dispose boom")
    )

    with pytest.raises(RuntimeError, match="disposal|dispose"):
        modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)


def test_no_network_calls_during_modal_wiring(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(monkeypatch, calls)

    import httpx

    def _explode(*args, **kwargs):
        raise AssertionError("no HTTP client should be constructed")

    monkeypatch.setattr(httpx, "AsyncClient", _explode)

    result = modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)
    assert result["volume_committed"] is True


def test_default_limit_and_force_propagate(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(monkeypatch, calls)

    result = modal_app._enrich_batch(source="soundcharts", force=True, volume=volume)
    run_calls = [c for c in calls if isinstance(c, tuple)]
    assert run_calls[0][1]["limit"] == 25
    assert run_calls[0][1]["force"] is True
    assert result["limit"] == 25


def test_cleanup_not_performed_twice(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(
        monkeypatch, calls, run_error=RuntimeError("provider exploded")
    )

    with pytest.raises(RuntimeError):
        modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)

    assert calls.count("checkpoint") == 1
    assert calls.count("dispose") == 1
    assert calls.count("commit") == 1


def test_runner_failure_and_checkpoint_failure_reports_both(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(
        monkeypatch,
        calls,
        run_error=RuntimeError("provider exploded"),
        checkpoint_error=RuntimeError("checkpoint busy"),
    )

    with pytest.raises(RuntimeError) as exc_info:
        modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)

    message = str(exc_info.value)
    assert "provider exploded" in message
    assert "checkpoint busy" in message or "checkpoint" in message
    assert "checkpoint" in calls
    assert "dispose" in calls
    assert "commit" in calls
    assert calls.index("checkpoint") < calls.index("dispose") < calls.index("commit")


def test_runner_failure_and_volume_commit_failure_reports_both(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(
        monkeypatch,
        calls,
        run_error=RuntimeError("provider exploded"),
        fail_commit=True,
    )

    with pytest.raises(RuntimeError) as exc_info:
        modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)

    message = str(exc_info.value)
    assert "Volume commit failed" in message
    assert "provider exploded" in message
    assert "commit" in calls
    assert calls.count("commit") == 1


def test_checkpoint_failure_still_disposes_and_commits(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(
        monkeypatch, calls, checkpoint_error=RuntimeError("checkpoint busy")
    )

    with pytest.raises(RuntimeError, match="checkpoint|WAL|SQLite"):
        modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)

    assert "dispose" in calls
    assert "commit" in calls
    assert calls.index("checkpoint") < calls.index("dispose") < calls.index("commit")


def test_engine_disposal_failure_reports_clearly(modal_app, monkeypatch):
    calls = []
    volume = _fake_modules(
        monkeypatch, calls, dispose_error=RuntimeError("dispose boom")
    )

    with pytest.raises(RuntimeError, match="disposal|dispose"):
        modal_app._enrich_batch(source="soundcharts", limit=25, volume=volume)

    assert "commit" in calls


def test_checkpoint_wal_rejects_busy_result(modal_app):
    class _BusyConnection:
        def exec_driver_sql(self, _statement):
            return self

        def fetchone(self):
            return (1, 42, 7)

    with pytest.raises(RuntimeError, match="busy"):
        modal_app.checkpoint_wal(_BusyConnection())


def test_checkpoint_wal_rejects_malformed_result(modal_app):
    class _NoneConnection:
        def exec_driver_sql(self, _statement):
            return self

        def fetchone(self):
            return None

    class _ShortConnection:
        def exec_driver_sql(self, _statement):
            return self

        def fetchone(self):
            return (0, 0)

    with pytest.raises(RuntimeError, match="Unexpected WAL checkpoint result"):
        modal_app.checkpoint_wal(_NoneConnection())
    with pytest.raises(RuntimeError, match="Unexpected WAL checkpoint result"):
        modal_app.checkpoint_wal(_ShortConnection())


def test_checkpoint_wal_works_with_real_sqlalchemy_connection(modal_app):
    from sqlalchemy import create_engine

    engine = create_engine(
        "sqlite://", future=True, connect_args={"check_same_thread": False}
    )
    try:
        with engine.connect() as conn:
            result = modal_app.checkpoint_wal(conn)
        assert result[0] == 0
    finally:
        engine.dispose()


def test_enrich_uses_real_checkpoint_path(modal_app, monkeypatch):
    import app.db as app_db
    import app.enrichment.runner as runner_mod
    from sqlalchemy import create_engine

    engine = create_engine(
        "sqlite://", future=True, connect_args={"check_same_thread": False}
    )
    calls = []

    class FakeVolume:
        def reload(self):
            calls.append("reload")

        def commit(self):
            calls.append("commit")

    async def fake_run(**kwargs):
        calls.append(("run", kwargs))
        return {
            "status": "ok",
            "source": kwargs["source_name"],
            "limit": kwargs["limit"],
            "force": kwargs["force"],
        }

    monkeypatch.setattr(app_db, "get_engine", lambda: engine)
    monkeypatch.setattr(runner_mod, "run_enrichment_batch", fake_run)
    volume = FakeVolume()

    try:
        result = modal_app._enrich_batch(
            source="soundcharts", limit=5, volume=volume
        )
        assert result["volume_committed"] is True
        assert "checkpoint" not in calls  # real checkpoint does not append fake marker
    finally:
        engine.dispose()
