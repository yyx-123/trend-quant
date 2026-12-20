"""一次性物理退役已确认废弃的表；默认 dry-run，--apply 才执行。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from core.paths import data_dir  # noqa: E402
from data.storage.db import init_db, record_job_run_safely  # noqa: E402

RETIRE_TABLES = (
    "batch_backtest_symbol_features",
    "batch_backtest_cells",
    "batch_backtest_runs",
    "market_data_qfq_weekly_fitted",
    "market_data_qfq_monthly_fitted",
    "stock_category_archive",
    "portfolio_backtest_runs",
    "position_strategies",
)


def retire_tables(*, db, apply: bool = False) -> dict:
    with db.connect() as conn:
        existing = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "batch_backtest_runs" in existing:
            running = conn.execute(
                "SELECT COUNT(*) FROM batch_backtest_runs WHERE status='running'"
            ).fetchone()[0]
            if running:
                raise RuntimeError("存在 running 批量回测，拒绝退役")
        before = {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in RETIRE_TABLES if table in existing
        }
        if apply:
            conn.execute("BEGIN IMMEDIATE")
            for table in RETIRE_TABLES:
                if table in existing:
                    conn.execute(f"DROP TABLE {table}")
        remaining = [
            table for table in RETIRE_TABLES if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
        ]
        foreign_keys = conn.execute("PRAGMA foreign_key_check").fetchall()
    if apply and remaining:
        raise RuntimeError(f"退役后仍存在目标表：{remaining}")
    return {
        "status": "completed" if apply else "dry_run",
        "applied": apply,
        "before": before,
        "remaining": remaining,
        "foreign_key_violations": [list(row) for row in foreign_keys],
        "timestamp": datetime.now().isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = init_db()
    result = retire_tables(db=db, apply=args.apply)
    output = data_dir() / "ops" / "market_expansion" / "legacy_retirement.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.apply:
        record_job_run_safely("legacy_retirement", result, status="completed")
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
