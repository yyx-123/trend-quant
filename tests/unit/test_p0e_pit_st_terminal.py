"""P0-E：点时生命周期、ST 覆盖、退市终局与分日期费用。"""

from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace

import numpy as np
import pytest

from engine.models import Account, Position
from gateway.panel import Panel
from gateway.service import Gateway
from portfolio.context import PanelView

pytestmark = pytest.mark.unit


def _save_meta(db, symbol, **overrides):
    row = {
        "symbol": symbol, "name": symbol, "enabled": 1, "asset_type": "stock",
        "category_l1": "股票", "category_l2": "测试", "list_status": "L",
    }
    row.update(overrides)
    db.save_instrument_metadata([row])


def _bound(db, day):
    return Gateway(db).bind(
        as_of=datetime.combine(day, time(15)), caller_layer="test",
    )


def test_lifecycle_ipo_and_delisted_history(test_db):
    _save_meta(test_db, "IPO.SS", start_date="2018-01-01")
    _save_meta(
        test_db, "DEL.SS", start_date="2010-01-01", delist_date="2020-12-31",
        list_status="D", enabled=0,
    )
    bound = _bound(test_db, date(2019, 6, 1))
    assert bound.get_lifecycle_status("IPO.SS", date(2017, 1, 1)) == "not_listed"
    assert bound.get_lifecycle_status("IPO.SS", date(2019, 1, 1)) == "listed"
    assert bound.get_lifecycle_status("DEL.SS", date(2019, 1, 1)) == "listed"
    assert _bound(test_db, date(2021, 1, 1)).get_lifecycle_status(
        "DEL.SS", date(2021, 1, 1)
    ) == "delisted"

    panel = Panel(
        dates=(date(2019, 1, 1),), symbols=("IPO.SS", "DEL.SS"),
        data={"close": np.ones((1, 2)), "amount": np.ones((1, 2)) * 1e8},
        provisional=np.zeros((1, 2), dtype=bool),
    )
    ctx = SimpleNamespace(
        gateway=bound, panel=PanelView(panel, 0), date=panel.dates[0],
        as_of=datetime.combine(panel.dates[0], time(15)),
    )
    from portfolio.slots.universe import CategoryFilterUniverse

    members = CategoryFilterUniverse({"enabled_only": True}).members(ctx)
    assert sorted(m.symbol for m in members) == ["DEL.SS", "IPO.SS"]


def test_st_coverage_as_of_and_future_tamper(test_db):
    _save_meta(test_db, "AAA.SS", start_date="2010-01-01")
    test_db.save_stock_st_coverage({
        "symbol": "AAA.SS", "coverage_start": "2020-01-01", "coverage_end": "2022-12-31",
        "known_at": "2020-01-01 00:00:00", "source": "test", "data_version": 1,
    })
    test_db.save_stock_st_days([{
        "symbol": "AAA.SS", "trade_date": "2021-05-01",
        "known_at": "2021-05-01 16:00:00", "source": "test", "data_version": 2,
    }])
    current = _bound(test_db, date(2022, 1, 1))
    assert current.get_st_status("AAA.SS", date(2021, 5, 1)) == "st"
    assert current.get_st_status("AAA.SS", date(2021, 5, 2)) == "non_st"
    assert current.get_st_status("AAA.SS", date(2019, 1, 1)) == "unknown"
    assert current.get_st_status("MISSING.SS", date(2021, 5, 1)) == "unknown"
    before_future_fact = _bound(test_db, date(2021, 4, 1))
    assert before_future_fact.get_st_status("AAA.SS", date(2021, 5, 1)) == "unknown"

    test_db.save_stock_st_days([{
        "symbol": "AAA.SS", "trade_date": "2021-05-02",
        "known_at": "2025-01-01 00:00:00", "source": "future", "data_version": 3,
    }])
    assert current.get_st_status("AAA.SS", date(2021, 5, 2)) == "non_st"
    future = _bound(test_db, date(2025, 1, 2))
    assert future.get_st_status("AAA.SS", date(2021, 5, 2)) == "st"


def test_st_exclusion_requires_complete_coverage(test_db):
    _save_meta(test_db, "AAA.SS", start_date="2010-01-01")
    _save_meta(test_db, "BBB.SS", start_date="2010-01-01")
    test_db.save_stock_st_coverage({
        "symbol": "AAA.SS", "coverage_start": "2020-01-01", "coverage_end": "2022-12-31",
        "known_at": "2020-01-01", "source": "test", "data_version": 1,
    })
    day = date(2021, 5, 1)
    panel = Panel(
        dates=(day,), symbols=("AAA.SS", "BBB.SS"),
        data={"close": np.ones((1, 2)), "amount": np.ones((1, 2)) * 1e8},
        provisional=np.zeros((1, 2), dtype=bool),
    )
    ctx = SimpleNamespace(
        gateway=_bound(test_db, day), panel=PanelView(panel, 0), date=day,
        as_of=datetime.combine(day, time(15)),
    )
    from portfolio.slots.universe import CategoryFilterUniverse

    module = CategoryFilterUniverse({"enabled_only": True, "exclude_st": True})
    assert [m.symbol for m in module.members(ctx)] == ["AAA.SS"]
    assert any(r["reason"] == "ST_unknown" for r in module.coverage_report)


def test_future_classification_metadata_is_as_of_filtered(test_db):
    _save_meta(test_db, "FUT.SS", category_l2="未来行业", known_at="2025-01-01")
    early = _bound(test_db, date(2020, 1, 1))
    late = _bound(test_db, date(2025, 1, 2))
    assert early.metadata.instruments(["FUT.SS"]) == {}
    assert late.metadata.instruments(["FUT.SS"])["FUT.SS"]["category_l2"] == "未来行业"


def test_trade_date_stamp_tax_and_legacy_fee_profile():
    from engine.fees import sell_proceeds
    from engine.profiles import CN_STOCK

    kwargs = dict(
        reference_price=10.0, slippage_base=0.0, slippage_tail=0.0,
        quantity=10000, profile=CN_STOCK, asset_type="stock",
    )
    assert sell_proceeds(**kwargs, trade_date=date(2015, 1, 5))["stamp_tax"] == 100.0
    assert sell_proceeds(**kwargs, trade_date=date(2024, 1, 5))["stamp_tax"] == 50.0
    assert sell_proceeds(**{**kwargs, "asset_type": "etf"}, trade_date=date(2015, 1, 5))["stamp_tax"] == 0.0
    assert sell_proceeds(**kwargs)["stamp_tax"] == 50.0


def test_delisting_terminal_policy_never_permanently_ffills():
    from portfolio.backtester import BacktestError, apply_delisting_settlement

    account = Account(cash=1000.0)
    account.positions["DEL.SS"] = Position(
        "DEL.SS", 100, 100, 10.0, date(2019, 1, 1), 10.0,
    )
    meta = {"DEL.SS": {"delist_date": "2020-12-31"}}
    with pytest.raises(BacktestError, match="terminal_unresolved"):
        apply_delisting_settlement(
            account, meta, date(2021, 1, 4), settlement_policy="terminal_unresolved",
        )
    event = apply_delisting_settlement(
        account, meta, date(2021, 1, 4), settlement_policy="write_off",
    )
    assert event["status"] == "terminal_write_off"
    assert account.positions == {}
    assert account.cash == 1000.0


def test_st_coverage_table_in_core_and_snapshot_profiles(tmp_path):
    from data.storage.db import Database

    for profile in ("core", "market_snapshot"):
        db = Database(tmp_path / f"{profile}.db", schema_profile=profile)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='stock_st_coverage'"
            ).fetchone()
        assert row is not None


def test_st_status_drives_daily_price_limit(test_db):
    import pandas as pd
    from gateway.tradability import compute_tradability

    day = date(2021, 5, 10)
    previous = date(2021, 5, 7)
    for symbol, is_st in (("AAA.SS", True), ("BBB.SS", False)):
        _save_meta(test_db, symbol, start_date="2010-01-01")
        test_db.save_stock_st_coverage({
            "symbol": symbol, "coverage_start": "2021-01-01", "coverage_end": "2021-12-31",
            "known_at": "2021-01-01", "source": "test", "data_version": 1,
        })
        if is_st:
            test_db.save_stock_st_days([{
                "symbol": symbol, "trade_date": day.isoformat(),
                "known_at": "2021-05-10 15:00:00", "source": "test", "data_version": 1,
            }])
    raw = {
        symbol: pd.Series([10.0, 10.5], index=[previous, day])
        for symbol in ("AAA.SS", "BBB.SS")
    }
    frame = compute_tradability(
        test_db, symbols=["AAA.SS", "BBB.SS"], dates=[day], raw_closes=raw,
        ex_factors={"AAA.SS": [], "BBB.SS": []},
        listing_dates={"AAA.SS": "2010-01-01", "BBB.SS": "2010-01-01"},
        asset_info={"AAA.SS": {"asset_type": "stock"}, "BBB.SS": {"asset_type": "stock"}},
        as_of=datetime.combine(day, time(15)),
    )
    rows = {r.symbol: r for r in frame.itertuples()}
    assert rows["AAA.SS"].st_status == "st"
    assert rows["AAA.SS"].is_limit_up is True
    assert rows["BBB.SS"].st_status == "non_st"
    assert rows["BBB.SS"].is_limit_up is False


def test_liquidity_coverage_distinguishes_missing_history_and_low_liquidity():
    from portfolio.slots.universe import LiquidityFilterUniverse

    days = (date(2021, 1, 4), date(2021, 1, 5))
    panel = Panel(
        dates=days, symbols=("AAA.SS", "BBB.SS", "CCC.SS"),
        data={
            "close": np.ones((2, 3)),
            "amount": np.array([[1e7, np.nan, 1e3], [1e7, np.nan, 1e3]]),
        },
        provisional=np.zeros((2, 3), dtype=bool),
    )
    metadata = SimpleNamespace(instruments=lambda: {
        s: {"enabled": 1, "asset_type": "stock"} for s in panel.symbols
    })
    ctx = SimpleNamespace(
        gateway=SimpleNamespace(metadata=metadata), panel=PanelView(panel, 1),
        date=days[-1], as_of=datetime.combine(days[-1], time(15)),
    )
    module = LiquidityFilterUniverse({"min_amount20": 1e8})
    module.members(ctx)
    reasons = {r["reason"] for r in module.coverage_report}
    assert {"active_but_no_bar", "insufficient_history", "low_liquidity"} <= reasons
