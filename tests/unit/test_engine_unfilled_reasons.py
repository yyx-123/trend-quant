"""engine_unfilled 未成交原因三方一致性（T001/B1 回归）。

事故背景：matcher 自 R16/R17 起产出第 7 种未成交原因 below_min_order，但
engine.models.UNFILLED_REASONS 与 db.py 建表 CHECK 均未同步——触发该路径的
run 在 finish_run 批量落库时 IntegrityError，全部计算作废（研究实验
E0004/E0006 因此 failed）。本文件钉住三方一致性：

1. 枚举里的每个原因都能落库（schema ⊇ 枚举）；
2. below_min_order 真实落库（事故路径的直接回归）；
3. 存量库迁移：旧 CHECK 重建为新 CHECK，行/id 保留、触发器与索引重建、幂等。
"""

from __future__ import annotations

import sqlite3

import pytest

from data.storage.db import Database
from engine.models import UNFILLED_REASONS

# 旧 schema 的 engine_unfilled（事故版本的 CHECK 白名单，缺 below_min_order）
_LEGACY_UNFILLED_DDL = """
CREATE TABLE engine_unfilled (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES engine_runs(run_id),
    order_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    decision_date TEXT NOT NULL,
    reason TEXT NOT NULL CHECK(reason IN
        ('limit_up','limit_down','suspended','t1_block','insufficient_cash','lot_rounding')),
    intent_snapshot_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT DEFAULT (datetime('now','localtime'))
);
"""


def _insert_run(db, run_id: str = "R-TEST-1") -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO engine_runs (run_id, kind, strategy_ref, config_hash,"
            " data_version, engine_version, git_hash, started_at, status)"
            " VALUES (?, 'backtest', 'test', 'hash', 1, '1.0.0', 'g',"
            " datetime('now'), 'finished')",
            (run_id,),
        )


def _table_sql(db, name: str) -> str:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name = ?",
            (name,),
        ).fetchone()
    assert row is not None, f"table {name} missing"
    return row["sql"]


def test_fresh_schema_check_covers_enum(tmp_path):
    """建表 CHECK 必须覆盖枚举全集（防未来再加原因时只改一端）。"""
    db = Database(tmp_path / "fresh.db")
    sql = _table_sql(db, "engine_unfilled")
    for reason in UNFILLED_REASONS:
        assert f"'{reason}'" in sql, f"reason {reason!r} missing from CHECK"


def test_below_min_order_persists(tmp_path):
    """事故路径回归：below_min_order 落库不再 IntegrityError。"""
    db = Database(tmp_path / "fresh.db")
    _insert_run(db)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO engine_unfilled (run_id, order_id, symbol, decision_date,"
            " reason) VALUES ('R-TEST-1', 'O1', '510300.SS', '2024-01-05',"
            " 'below_min_order')"
        )
    with db.connect() as conn:
        reason = conn.execute(
            "SELECT reason FROM engine_unfilled WHERE order_id = 'O1'"
        ).fetchone()["reason"]
    assert reason == "below_min_order"


def test_legacy_check_migrated_with_data_preserved(tmp_path):
    """存量库迁移：旧 CHECK → 新 CHECK，行与 id 保留，索引/触发器重建。"""
    path = tmp_path / "legacy.db"
    db = Database(path)
    _insert_run(db)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO engine_unfilled (id, run_id, order_id, symbol,"
            " decision_date, reason) VALUES (7, 'R-TEST-1', 'O1', '510300.SS',"
            " '2024-01-05', 'limit_up')"
        )
    # 降级成事故前的旧 schema（触发器不阻 DROP TABLE；行先搬回）
    raw = sqlite3.connect(path)
    raw.executescript(
        "DROP TABLE engine_unfilled;\n" + _LEGACY_UNFILLED_DDL
    )
    raw.execute(
        "INSERT INTO engine_unfilled (id, run_id, order_id, symbol, decision_date,"
        " reason) VALUES (7, 'R-TEST-1', 'O1', '510300.SS', '2024-01-05', 'limit_up')"
    )
    raw.commit()
    raw.close()

    migrated = Database(path)  # _migrate_schema 触发重建
    sql = _table_sql(migrated, "engine_unfilled")
    assert "below_min_order" in sql, "CHECK not upgraded"
    with migrated.connect() as conn:
        row = conn.execute("SELECT id, reason FROM engine_unfilled").fetchone()
        assert (row["id"], row["reason"]) == (7, "limit_up"), "legacy row/id lost"
        conn.execute(
            "INSERT INTO engine_unfilled (run_id, order_id, symbol, decision_date,"
            " reason) VALUES ('R-TEST-1', 'O2', '510300.SS', '2024-01-06',"
            " 'below_min_order')"
        )
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
            " AND name = 'engine_unfilled_old'"
        ).fetchone()[0] == 0, "residual old table"
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name = 'idx_engine_unfilled_run'"
        ).fetchone()[0] == 1, "index not rebuilt on new table"
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'trg_engine_unfilled%'"
        ).fetchone()[0] == 2, "append-only triggers not rebuilt"

    Database(path)  # 幂等：第二次初始化不炸、不重复搬

    with pytest.raises(sqlite3.IntegrityError):
        with migrated.connect() as conn:
            conn.execute("DELETE FROM engine_unfilled")
