"""P0-D：真实成交驱动的账户级交易日冷却。"""

from __future__ import annotations

from datetime import date, datetime
from types import MappingProxyType, SimpleNamespace

import numpy as np
import pytest

from engine.models import OrderIntent
from portfolio.registry import fresh_registry
from portfolio.slots import register_builtin_modules
from portfolio.strategy import parse_strategy_config

pytestmark = pytest.mark.unit


@pytest.fixture
def registry():
    reg = fresh_registry()
    register_builtin_modules(reg)
    return reg


def test_trading_day_distance_weekend_and_long_holiday():
    from core.calendar import trading_day_distance

    assert trading_day_distance(date(2024, 1, 5), date(2024, 1, 5)) == 0
    assert trading_day_distance(date(2024, 1, 5), date(2024, 1, 6)) == 0
    assert trading_day_distance(date(2024, 1, 5), date(2024, 1, 8)) == 1
    # 国庆长假：9/30 卖出后，10/8 是第一个后续交易日。
    assert trading_day_distance(date(2024, 9, 30), date(2024, 10, 7)) == 0
    assert trading_day_distance(date(2024, 9, 30), date(2024, 10, 8)) == 1
    with pytest.raises(ValueError):
        trading_day_distance(date(2024, 1, 8), date(2024, 1, 5))


def _gate_ctx(exit_day, current_day):
    return SimpleNamespace(
        date=current_day, last_exit_dates=MappingProxyType({"AAA.SS": exit_day}),
        gate_log=[],
    )


def test_cooldown_zero_n_minus_one_reject_n_allow(registry):
    gate = registry.require("reentry_cooldown@2", slot="portfolio_risk").factory({"days": 3})
    intent = OrderIntent("AAA.SS", date(2024, 1, 4), value=1000)
    assert gate.admit(_gate_ctx(date(2024, 1, 1), date(2024, 1, 1)), [intent], []) == []
    assert gate.admit(_gate_ctx(date(2024, 1, 1), date(2024, 1, 2)), [intent], []) == []
    assert gate.admit(_gate_ctx(date(2024, 1, 1), date(2024, 1, 3)), [intent], []) == []
    assert gate.admit(_gate_ctx(date(2024, 1, 1), date(2024, 1, 4)), [intent], []) == [intent]


def _write_market(db, *, n=16, limit_down_day=None):
    import pandas as pd

    days = pd.bdate_range("2024-01-01", periods=n)
    close = np.full(n, 10.0)
    if limit_down_day is not None:
        close[limit_down_day:] = 9.0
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


def _config(registry, *, days=2, freq="daily"):
    return parse_strategy_config({
        "name": "fill-cooldown",
        "universe": {"module": "static_list@1", "params": {"symbols": ["AAA.SS"]}},
        "signal": {"module": "always_entry@1", "params": {}},
        "rank": {"module": "by_freshness@1", "params": {}},
        "sizing": {"module": "fixed_slots@1", "params": {"slots": 1}},
        "portfolio_risk": [{"module": "reentry_cooldown@2", "params": {"days": days}}],
        "position_risk": {"module": "time_stop@1", "params": {"max_days": 2}},
        "execution": {"module": "tail_session@1", "params": {
            "slippage_base": 0.0, "slippage_tail": 0.0,
            "action_gate": {"freq": freq},
        }},
    }, registry)


@pytest.mark.integration
def test_unfilled_exit_does_not_start_cooldown(test_db, registry):
    from portfolio.backtester import run_backtest

    days = _write_market(test_db, limit_down_day=1)
    result = run_backtest(
        test_db, config=_config(registry, days=2), registry=registry,
        start=days[0].date(), end=days[7].date(), store=False,
    )
    sells = [t for t in result["trades"] if t["side"] == "sell"]
    buys = [t for t in result["trades"] if t["side"] == "buy"]
    assert sells[0]["date"] == days[2].date()  # day1 跌停，day2 才成交
    assert buys[0]["date"] == days[0].date()
    assert buys[1]["date"] == days[4].date()  # 成交日 0、day3=1 拒绝、day4=2 允许
    assert buys[1]["date"] != days[3].date()


@pytest.mark.integration
def test_weekly_non_action_exit_is_not_lost(test_db, registry):
    from portfolio.backtester import run_backtest

    days = _write_market(test_db)
    result = run_backtest(
        test_db, config=_config(registry, days=1, freq="weekly"), registry=registry,
        start=days[0].date(), end=days[9].date(), store=False,
    )
    sells = [t for t in result["trades"] if t["side"] == "sell"]
    buys = [t for t in result["trades"] if t["side"] == "buy"]
    assert sells[0]["date"] == days[1].date()
    assert buys[1]["date"] == days[5].date()  # 下周一行动日，而非漏记退出后立即买回


def test_live_last_exit_dates_rebuild_latest_and_fail_closed():
    from portfolio.live import rebuild_last_exit_dates

    trades = [
        {"symbol": "AAA.SS", "status": "closed", "sell_date": "2024-01-02"},
        {"symbol": "aaa.ss", "status": "closed", "sell_date": "2024-01-05"},
        {"symbol": "AAA.SS", "status": "open", "sell_date": None},
        {"symbol": "BBB.SS", "status": "closed", "sell_date": "2024-01-03"},
    ]
    first = rebuild_last_exit_dates(trades)
    second = rebuild_last_exit_dates(trades)  # 模拟进程重启后仅由账本重建
    assert first == second
    assert first["AAA.SS"] == date(2024, 1, 5)
    assert first["BBB.SS"] == date(2024, 1, 3)
    with pytest.raises(ValueError, match="sell_date"):
        rebuild_last_exit_dates([{"symbol": "BAD.SS", "status": "closed", "sell_date": "bad"}])
    with pytest.raises(ValueError, match="sell_date"):
        rebuild_last_exit_dates([{"symbol": "BAD.SS", "status": "closed", "sell_date": None}])


@pytest.mark.integration
def test_live_manual_or_other_strategy_sale_drives_cooldown(test_db, registry):
    from portfolio import library
    from portfolio.live import generate_daily_list

    days = _write_market(test_db)
    cfg = _config(registry, days=2)
    library.ensure_strategy(test_db, "live-cooldown")
    version = library.add_version(test_db, "live-cooldown", cfg)
    user = test_db.create_user("cooldown-user", "pass12345")
    trade = test_db.create_manual_trade(
        user["id"], "AAA.SS", days[0].date().isoformat(), 10.0, 100,
    )
    test_db.close_manual_trade(trade["id"], days[1].date().isoformat(), 10.0)

    blocked = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=datetime.combine(days[2].date(), datetime.min.time()).replace(hour=14),
        registry=registry,
    )
    assert blocked["buys"] == []
    assert any(g["gate"] == "reentry_cooldown" for g in blocked["gate_log"])

    allowed = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=datetime.combine(days[3].date(), datetime.min.time()).replace(hour=14),
        registry=registry,
    )
    assert [b["symbol"] for b in allowed["buys"]] == ["AAA.SS"]
