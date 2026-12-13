"""Schema Profile、只读连接与配置隔离的集成验收。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from core.strategy_config import get_strategy_config, invalidate_strategy_config_cache
from data.indicator_store import get_series, get_series_bulk
from data.storage.db import Database


def _tables(db: Database) -> set[str]:
    with db.connect() as conn:
        return {
            row["name"] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }


def test_profile_init_does_not_depend_on_system_temp_directory(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setenv("TMP", str(tmp_path / "missing" / "blocked"))
    monkeypatch.setattr(tempfile, "tempdir", None)
    db = Database(tmp_path / "no-temp.db", schema_profile="research")
    assert "research_topics" in _tables(db)
    assert Database.backup_to.__doc__


def test_research_profile_has_research_and_engine_but_no_production_or_market(tmp_path):
    path = tmp_path / "research.db"
    db = Database(path, schema_profile="research")
    names = _tables(db)
    assert {"research_topics", "research_charters", "research_reviews", "engine_runs",
            "portfolio_strategy_versions", "app_config"} <= names
    assert "users" not in names
    assert "market_data_qfq" not in names
    assert "portfolio_live_lists" not in names
    # 重复初始化必须幂等，且迁移不得访问 users/batch 等非本 Profile 表。
    assert _tables(Database(path, schema_profile="research")) == names


def test_production_and_market_snapshot_profiles_have_distinct_tables(tmp_path):
    production = Database(tmp_path / "production.db", schema_profile="production")
    production_names = _tables(production)
    assert {"users", "market_data_qfq", "rule_strategies"} <= production_names
    assert "research_topics" not in production_names

    snapshot = Database(tmp_path / "snapshot.db", schema_profile="market_snapshot")
    snapshot_names = _tables(snapshot)
    assert {"market_data_qfq", "ex_factors", "indicator_daily", "trend_daily"} <= snapshot_names
    assert "engine_runs" not in snapshot_names
    assert "users" not in snapshot_names
    assert "market_data_qfq_weekly_fitted" not in snapshot_names


def test_readonly_connection_is_query_only_and_cannot_backup(tmp_path):
    path = tmp_path / "market.db"
    Database(path, schema_profile="market_snapshot")
    readonly = Database(path, schema_profile="market_snapshot", readonly=True)
    with readonly.connect() as conn:
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE forbidden(id INTEGER)")
    with pytest.raises(RuntimeError, match="read-only"):
        readonly.backup_to()
    assert "forbidden" not in _tables(readonly)


def test_immutable_requires_readonly_and_opens_frozen_snapshot(tmp_path):
    source = Database(tmp_path / "source.db", schema_profile="market_snapshot")
    frozen_path = tmp_path / "frozen.db"
    with source.connect() as conn:
        conn.execute(f"VACUUM INTO '{str(frozen_path).replace(chr(39), chr(39) * 2)}'")
    frozen = Database(
        frozen_path, schema_profile="market_snapshot", readonly=True, immutable=True
    )
    assert frozen.immutable is True
    assert "market_data_qfq" in _tables(frozen)
    with pytest.raises(ValueError, match="readonly=True"):
        Database(frozen_path, schema_profile="market_snapshot", immutable=True)


def test_immutable_rejects_live_wal_sidecars(tmp_path):
    path = tmp_path / "wal-market.db"
    Database(path, schema_profile="market_snapshot")
    Path(str(path) + "-wal").write_bytes(b"live-wal")
    with pytest.raises(ValueError, match="WAL/SHM side files"):
        Database(path, schema_profile="market_snapshot", readonly=True, immutable=True)


def test_strategy_config_cache_is_isolated_by_explicit_database(tmp_path):
    first = Database(tmp_path / "first.db", schema_profile="research")
    second = Database(tmp_path / "second.db", schema_profile="research")
    first.set_config("strategy", {"adjust": "qfq"})
    second.set_config("strategy", {"adjust": "hfq"})
    invalidate_strategy_config_cache()
    assert get_strategy_config(first)["adjust"] == "qfq"
    assert get_strategy_config(second)["adjust"] == "hfq"
    assert get_strategy_config(first)["adjust"] == "qfq"

    empty = Database(tmp_path / "empty.db", schema_profile="research")
    invalidate_strategy_config_cache()
    assert get_strategy_config(empty)["adjust"] == "qfq"
    assert empty.get_config("strategy", default=None) is None  # 研究库禁止自动 seed


def test_ema_live_fallback_never_uses_global_database(tmp_path, monkeypatch):
    path = tmp_path / "ema-fallback.db"
    db = Database(path, schema_profile="market_snapshot")
    db.set_config("strategy", {"n_short": 2, "n_mid": 4, "n_long": 6})
    days = pd.bdate_range("2023-01-02", periods=20)
    frame = pd.DataFrame({
        "time": days, "open": 10.0, "high": 11.0, "low": 9.0,
        "close": range(1, 21), "volume": 1000, "amount": 10_000,
    })
    db.save_market_data("AAA001.SS", frame, price_mode="qfq")
    readonly = Database(path, schema_profile="market_snapshot", readonly=True)
    monkeypatch.setattr(
        "data.storage.db.get_db",
        lambda: (_ for _ in ()).throw(AssertionError("global get_db must not be used")),
    )
    invalidate_strategy_config_cache()
    assert not get_series("AAA001.SS", "ema_s", db=readonly).empty
    assert get_series_bulk(["AAA001.SS"], "ema_m", db=readonly)["AAA001.SS"].size == 20


def test_snapshot_without_cached_indicators_still_computes_live(tmp_path):
    path = tmp_path / "live-fallback.db"
    db = Database(path, schema_profile="market_snapshot")
    days = pd.bdate_range("2023-01-02", periods=80)
    close = pd.Series(range(1, 81), dtype=float)
    frame = pd.DataFrame({
        "time": days, "open": close, "high": close + 1, "low": close - 1,
        "close": close, "volume": 1_000_000, "amount": close * 1_000_000,
    })
    db.save_market_data("AAA001.SS", frame, price_mode="qfq")
    db.save_market_data("AAA001.SS", frame, price_mode="raw")
    readonly = Database(path, schema_profile="market_snapshot", readonly=True)
    series = get_series("AAA001.SS", "trend_score", db=readonly)
    assert not series.empty
    assert _tables(readonly) == _tables(db)
