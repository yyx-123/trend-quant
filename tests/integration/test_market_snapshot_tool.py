"""版本化行情快照工具端到端验收。"""

from __future__ import annotations

import json
import os
import runpy
import sqlite3
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from data.storage.db import Database

ROOT = Path(__file__).resolve().parents[2]


def test_create_market_snapshot_is_immutable_and_never_overwrites(tmp_path):
    # legacy 源库模拟历史 ALTER TABLE 演进：列顺序/遗留列与目标快照不同。
    source = Database(tmp_path / "source.db")
    days = pd.bdate_range("2023-01-02", periods=5)
    frame = pd.DataFrame({
        "time": days, "open": 10.0, "high": 11.0, "low": 9.0,
        "close": 10.0, "volume": 1000, "amount": 10_000,
    })
    source.save_market_data("AAA001.SS", frame, price_mode="qfq")
    with source.connect() as conn:
        # 复现真库历史列序：updated_at 在 enabled/asset_type/start_date 之前。
        rows = conn.execute("PRAGMA table_info(instrument_metadata)").fetchall()
        columns = [row["name"] for row in rows]
        tail = ["updated_at", "enabled", "stop_atr_mul", "risk_budget_pct", "asset_type", "start_date"]
        ordered = [name for name in columns if name not in tail] + tail
        quoted = ", ".join(f'"{name}"' for name in ordered)
        conn.execute("ALTER TABLE instrument_metadata RENAME TO instrument_metadata_canonical")
        conn.execute(
            f"CREATE TABLE instrument_metadata AS SELECT {quoted} FROM instrument_metadata_canonical"
        )
        conn.execute("DROP TABLE instrument_metadata_canonical")
        conn.execute(
            """INSERT INTO instrument_metadata
               (symbol, name, enabled, asset_type, start_date, category_l1, updated_at)
               VALUES ('AAA001.SS', '测试标的', 1, 'etf', '2020-01-01', '测试', '2023-01-01')"""
        )
        actual_order = [row["name"] for row in conn.execute("PRAGMA table_info(instrument_metadata)")]
        assert actual_order[-6:] == tail
    source.set_config("strategy", {"adjust": "qfq"})
    source.set_config("sw2021_tree", {"root": "test"})
    source.set_config("research.holdout_start", "2025-01-01")
    source.set_config("portfolio.live_strategy_version_id", "must-not-copy")
    with source.connect() as conn:
        for legacy_column in ("ema5", "ema10", "ema20"):
            conn.execute(f"ALTER TABLE indicator_daily ADD COLUMN {legacy_column} REAL")
    output = tmp_path / "snapshots" / "market_snapshot_test.db"
    command = [
        sys.executable, str(ROOT / "scripts" / "create_market_snapshot.py"),
        "--source-db", str(source.db_path), "--output", str(output),
        "--include-indicator-cache",
    ]
    result = subprocess.run(
        command, cwd=ROOT, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    manifest = json.loads(result.stdout)
    assert manifest["ok"] is True
    assert manifest["rows"]["market_data_qfq"] == 5
    assert output.with_suffix(".json").exists()
    assert not list(output.parent.glob("*.tmp-*"))

    snapshot = Database(
        output, schema_profile="market_snapshot", readonly=True, immutable=True
    )
    with snapshot.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM market_data_qfq").fetchone()[0] == 5
        assert conn.execute("SELECT COUNT(*) FROM indicator_daily").fetchone()[0] == 0
        metadata = conn.execute(
            "SELECT enabled, asset_type, start_date FROM instrument_metadata WHERE symbol='AAA001.SS'"
        ).fetchone()
        assert tuple(metadata) == (1, "etf", "2020-01-01")
        keys = {row[0] for row in conn.execute("SELECT key FROM app_config")}
        assert keys == {"strategy", "sw2021_tree"}
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO indicator_daily(symbol) VALUES ('x')")

    repeated = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, timeout=60, check=False,
    )
    assert repeated.returncode == 1
    assert "already exists" in repeated.stdout


def test_snapshot_manifest_publish_failure_rolls_back_database(tmp_path, monkeypatch):
    source = Database(tmp_path / "source.db", schema_profile="market_snapshot")
    output = tmp_path / "snapshots" / "half-published.db"
    namespace = runpy.run_path(str(ROOT / "scripts" / "create_market_snapshot.py"))
    real_link = os.link

    def fail_manifest_link(src, dst):
        if Path(dst) == output.with_suffix(".json"):
            raise OSError("simulated manifest publish failure")
        return real_link(src, dst)

    monkeypatch.setattr(os, "link", fail_manifest_link)
    with pytest.raises(OSError, match="simulated manifest publish failure"):
        namespace["create_market_snapshot"](source.db_path, output)
    assert not output.exists()
    assert not output.with_suffix(".json").exists()
    assert not list(output.parent.glob("*.tmp-*"))


def test_snapshot_missing_required_table_leaves_no_partial_output(tmp_path):
    source = Database(tmp_path / "broken-source.db", schema_profile="market_snapshot")
    with source.connect() as conn:
        conn.execute("DROP TABLE ex_factors")
    output = tmp_path / "snapshots" / "broken.db"
    result = subprocess.run(
        [
            sys.executable, str(ROOT / "scripts" / "create_market_snapshot.py"),
            "--source-db", str(source.db_path), "--output", str(output),
        ],
        cwd=ROOT, capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 1
    assert "missing required tables" in result.stdout
    assert not output.exists()
    assert not list(output.parent.glob("*.tmp-*"))
