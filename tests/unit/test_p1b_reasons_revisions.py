"""P1-B：全交易来源、不可变 live revision 与分类对账。"""

from __future__ import annotations

from datetime import date, datetime
import json
import sqlite3

import numpy as np
import pytest

from engine.store import EngineStore
from portfolio.registry import fresh_registry
from portfolio.slots import register_builtin_modules
from portfolio.strategy import parse_strategy_config

pytestmark = pytest.mark.unit


@pytest.fixture
def registry():
    reg = fresh_registry()
    register_builtin_modules(reg)
    return reg


def _market(db, n=12):
    import pandas as pd

    days = pd.bdate_range("2024-03-04", periods=n)
    close = np.full(n, 10.0)
    frame = pd.DataFrame({
        "time": days, "open": close, "high": close, "low": close, "close": close,
        "volume": np.full(n, 1e6), "amount": np.full(n, 1e7),
    })
    for mode in ("qfq", "raw"):
        db.save_market_data("AAA.SS", frame, price_mode=mode)
    db.save_instrument_metadata([{
        "symbol": "AAA.SS", "name": "AAA", "enabled": 1, "asset_type": "etf",
    }])
    return days


def _config(registry, *, live=False):
    return parse_strategy_config({
        "name": "reason-revision",
        "universe": {"module": "static_list@1", "params": {"symbols": ["AAA.SS"]}},
        "signal": {"module": "always_entry@1", "params": {}},
        "rank": {"module": "by_freshness@1", "params": {}},
        "sizing": {"module": "fixed_slots@1", "params": {"slots": 1}},
        "portfolio_risk": [],
        "position_risk": {"module": "none@1" if live else "time_stop@1",
                          "params": {} if live else {"max_days": 2}},
        "execution": {"module": "tail_session@1", "params": {
            "slippage_base": 0.0, "slippage_tail": 0.0,
        }},
    }, registry)


@pytest.mark.integration
def test_all_orders_fills_and_round_trips_trace_reason_module_order(test_db, registry):
    from portfolio.backtester import run_backtest
    from portfolio.reports import pair_round_trips

    days = _market(test_db)
    result = run_backtest(
        test_db, config=_config(registry), registry=registry,
        start=days[0].date(), end=days[3].date(), store=True,
    )
    orders = EngineStore.load_orders(test_db, result["run_id"])
    fills = EngineStore.load_fills(test_db, result["run_id"])
    assert orders and fills
    assert all(row["reason"] for row in orders)
    assert all(row["module_ref"] for row in orders)
    assert all(row["reason"] for row in fills)
    assert all(row["module_ref"] for row in fills)
    rounds = pair_round_trips(fills)
    assert rounds
    assert rounds[0]["entry_order_id"] and rounds[0]["exit_order_id"]
    assert rounds[0]["entry_reason"] != "legacy_reason_unavailable"
    assert rounds[0]["exit_reason"] == "time_stop"

    legacy = [
        dict(fill, reason="", module_ref="", order_reason="", order_module_ref="")
        for fill in fills[:2]
    ]
    legacy_round = pair_round_trips(legacy)[0]
    assert legacy_round["entry_reason"] == "legacy_reason_unavailable"
    assert legacy_round["exit_reason"] == "legacy_reason_unavailable"


def _seed_live(db, registry):
    from portfolio import library

    cfg = _config(registry, live=True)
    library.ensure_strategy(db, "revision-live")
    return library.add_version(db, "revision-live", cfg)


@pytest.mark.integration
def test_intraday_eod_revisions_immutable_and_signal_flip_separate(test_db, registry):
    from portfolio.live import compare_list_revisions, generate_daily_list

    days = _market(test_db)
    day = days[3].date()
    version = _seed_live(test_db, registry)
    intraday = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=1,
        as_of=datetime.combine(day, datetime.min.time()).replace(hour=14, minute=30),
        registry=registry,
    )
    assert intraday["revision_kind"] == "intraday_1430"
    assert intraday["buys"]
    user = test_db.create_user("revision-user", "pass12345")
    # 第二个清单使用 user 1；用 SQL 所属用户 1 的已有账户不可用时改用独立策略清单即可。
    test_db.create_manual_trade(
        1, "AAA.SS", day.isoformat(), 10.0, 100,
        live_revision_id=intraday["revision_id"],
    )
    eod = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=1,
        as_of=datetime.combine(day, datetime.min.time()).replace(hour=15, minute=30),
        registry=registry,
    )
    assert eod["revision_kind"] == "eod"
    assert eod["revision_id"] != intraday["revision_id"]
    with test_db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM portfolio_live_list_revisions WHERE strategy_version_id=? ORDER BY created_at,revision_id",
            (version["id"],),
        ).fetchall()
        assert len(rows) == 2
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE portfolio_live_list_revisions SET target_json='{}' WHERE revision_id=?",
                (intraday["revision_id"],),
            )
    comparison = compare_list_revisions(
        test_db, list_date=day.isoformat(), strategy_version_id=version["id"], user_id=1,
    )
    assert comparison["signal_flips"]
    assert "price_diffs" in comparison and "qty_mismatches" in comparison

    mismatched = __import__("portfolio.live", fromlist=["reconcile_daily_list"]).reconcile_daily_list(
        test_db, list_date=day.isoformat(), strategy_version_id=version["id"], user_id=1,
        revision_id=eod["revision_id"],
    )
    assert mismatched["calibration_sample_excluded"] is True
    assert mismatched["revision_mismatches"]
    assert mismatched["price_diffs"] == []


def test_report_contract_requires_human_and_actual_trade_chains():
    from scripts.research_report.validate_report_data import validate_report_data

    data = {
        "schema_version": "1.0", "report_contract_version": "1.1",
        "topic": {"id": "T1", "title": "t", "question": "q", "status": "concluded"},
        "source": {"research_db": "x"},
        "coverage": {"universe": "A", "time_range": "2023"},
        "summary": {"headline": "结论", "supported": [], "not_supported": [], "boundaries": []},
        "experiments": [{
            "id": "E1", "evaluation_module": "portfolio_backtest@1", "status": "verdicted",
            "evidence": {"performance_grade": "potential"}, "warnings": [],
        }],
        "next_actions": [
            {"priority": "P0", "title": "a", "action": "b", "acceptance": "c"},
            {"priority": "P1", "title": "a", "action": "b", "acceptance": "c"},
            {"priority": "P2", "title": "a", "action": "b", "acceptance": "c"},
        ],
    }
    errors = validate_report_data(data, require_final=True)
    assert any("human_readable_chain" in e for e in errors)
    assert any("trade_chain" in e for e in errors)
    data["experiments"][0]["human_readable_chain"] = "从标的池到买入、退出、风控和成交的完整说明"
    data["experiments"][0]["zero_trades"] = True
    data["experiments"][0]["zero_trade_explanation"] = "合成窗口内无有效候选，因此没有真实成交链"
    assert validate_report_data(data, require_final=True) == []


def test_scheduler_uses_1430_live_revision_time():
    from core.scheduler import LIVE_LIST_CRON_HOUR, LIVE_LIST_CRON_MINUTE

    assert (LIVE_LIST_CRON_HOUR, LIVE_LIST_CRON_MINUTE) == (14, 30)
