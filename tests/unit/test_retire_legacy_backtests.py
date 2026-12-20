import pytest

from data.storage.db import Database
from scripts.retire_legacy_backtests import RETIRE_TABLES, retire_tables


def _db_with_legacy_tables(tmp_path, running=0):
    db = Database(tmp_path / "retire.db", schema_profile="production")
    with db.connect() as conn:
        for table in RETIRE_TABLES:
            schema = "id TEXT PRIMARY KEY, status TEXT" if table == "batch_backtest_runs" else "id TEXT PRIMARY KEY"
            conn.execute(f"CREATE TABLE {table} ({schema})")
        conn.execute("INSERT INTO dashboard_snapshot(id,kind,as_of,computed_at,payload) VALUES (1,'dashboard','2026-12-18','2026-12-20','{}')")
    return db


def test_retire_dry_run_then_drop_only_explicit_tables(tmp_path):
    db = _db_with_legacy_tables(tmp_path)
    preview = retire_tables(db=db, apply=False)
    assert preview["status"] == "dry_run"
    assert len(preview["before"]) == len(RETIRE_TABLES)
    assert len(preview["remaining"]) == len(RETIRE_TABLES)
    result = retire_tables(db=db, apply=True)
    assert result["status"] == "completed"
    assert result["remaining"] == []
    assert result["foreign_key_violations"] == []
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM dashboard_snapshot").fetchone()[0] == 1


def test_retire_uses_running_batch_guard_when_legacy_shape_is_present(tmp_path):
    db = Database(tmp_path / "guard.db", schema_profile="production")
    with db.connect() as conn:
        conn.execute("CREATE TABLE batch_backtest_runs (status TEXT)")
        conn.execute("INSERT INTO batch_backtest_runs VALUES ('running')")
    with pytest.raises(RuntimeError, match="running"):
        retire_tables(db=db, apply=True)


def test_production_profile_does_not_recreate_retired_tables(tmp_path):
    db = Database(tmp_path / "clean.db", schema_profile="production")
    with db.connect() as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not (set(RETIRE_TABLES) & names)
