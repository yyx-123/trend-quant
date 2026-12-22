"""P0-E 评审修复的跨层回归：真实 run_backtest + EngineStore。

全部行情与数据库均为 tmp_path/test_db 中的合成数据；窗口不进入 holdout。
"""

from __future__ import annotations

import sqlite3
from datetime import date

import numpy as np
import pandas as pd
import pytest

from data.storage.db import Database
from engine.models import ExitOrderIntent
from engine.store import EngineStore
from portfolio.backtester import BacktestError, run_backtest
from portfolio.registry import ModuleSpec, fresh_registry
from portfolio.slots import register_builtin_modules
from portfolio.slots.portfolio_risk import PortfolioExitDecision
from portfolio.strategy import parse_strategy_config

pytestmark = pytest.mark.unit


class DatedLiquidation:
    """在指定日期卖出全部旧仓，制造真实的 tail sell fill。"""

    def __init__(self, params):
        self.exit_date = str(params["exit_date"])

    def admit(self, ctx, intents, pending_exits):
        return intents

    def evaluate_exits(self, ctx):
        if ctx.date.isoformat() != self.exit_date:
            return PortfolioExitDecision()
        return PortfolioExitDecision(
            exits=[
                ExitOrderIntent(
                    symbol, ctx.date, fill_mode="tail", reason="dated_liquidation"
                )
                for symbol in sorted(ctx.account.positions)
            ],
            reason="dated_liquidation",
        )

def registry():
    reg = fresh_registry()
    register_builtin_modules(reg)
    reg.register(
        ModuleSpec(
            slot="portfolio_risk",
            name="dated_liquidation",
            version=1,
            factory=DatedLiquidation,
            params_schema={"exit_date": {"type": "string", "required": True}},
        )
    )
    return reg


registry = pytest.fixture(registry)


def _write_symbol(db, symbol, days, closes, **metadata):
    closes = np.asarray(closes, dtype=float)
    frame = pd.DataFrame(
        {
            "time": pd.to_datetime(list(days)),
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": np.full(len(closes), 1_000_000),
            "amount": closes * 1_000_000,
        }
    )
    for mode in ("qfq", "raw"):
        db.save_market_data(symbol, frame, price_mode=mode)
    row = {
        "symbol": symbol,
        "name": symbol,
        "enabled": 1,
        "asset_type": "stock",
        "category_l1": "股票",
        "category_l2": "旧分类",
        "list_status": "L",
        "start_date": "2000-01-01",
    }
    row.update(metadata)
    db.save_instrument_metadata([row])


def _config(registry, symbols, *, exit_date=None, category=None):
    if category is None:
        universe = {"module": "static_list@1", "params": {"symbols": symbols}}
    else:
        universe = {
            "module": "category_filter@1",
            "params": {
                "asset_type": "all",
                "levels": {"category_l2": [category]},
            },
        }
    gates = []
    if exit_date is not None:
        gates.append(
            {
                "module": "dated_liquidation@1",
                "params": {"exit_date": exit_date},
            }
        )
    return parse_strategy_config(
        {
            "name": "review-fix-pit",
            "universe": universe,
            "signal": {"module": "always_entry@1", "params": {}},
            "rank": {"module": "by_freshness@1", "params": {}},
            "sizing": {"module": "fixed_slots@1", "params": {"slots": 1}},
            "portfolio_risk": gates,
            "position_risk": {"module": "none@1", "params": {}},
            "execution": {
                "module": "tail_session@1",
                "params": {"slippage_base": 0.0, "slippage_tail": 0.0},
            },
        },
        registry,
    )


def test_st_known_after_trade_date_does_not_change_historical_card_or_fill(
    test_db, registry, monkeypatch
):
    """trade_date < known_at <= run_end：run 末可见，不代表交易日已可见。

    非 ST 主板当日 +6% 可买；若错误地提前使用次日才知晓的 ST，5% 涨停卡
    会把该笔成交改成 limit_up unfilled。
    """
    from engine.engine import Engine

    symbol = "600001.SS"
    trade_day = date(2021, 1, 5)
    run_end = date(2021, 1, 6)
    _write_symbol(
        test_db,
        symbol,
        ["2021-01-04", "2021-01-05", "2021-01-06"],
        [10.0, 10.6, 10.6],
    )
    test_db.save_stock_st_coverage(
        {
            "symbol": symbol,
            "coverage_start": "2021-01-01",
            "coverage_end": "2021-12-31",
            "known_at": "2021-01-01 00:00:00",
            "source": "test",
            "data_version": 1,
        }
    )
    test_db.save_stock_st_days(
        [
            {
                "symbol": symbol,
                "trade_date": trade_day.isoformat(),
                "known_at": "2021-01-06 09:00:00",
                "source": "late-arriving-test-fact",
                "data_version": 2,
            }
        ]
    )

    seen_cards = []
    original_buy = Engine.buy

    def spy_buy(self, *args, **kwargs):
        card = kwargs["card"]
        seen_cards.append(
            (
                kwargs["day"],
                kwargs["intent"].symbol,
                card.suspended,
                card.is_limit_up,
                card.is_limit_down,
            )
        )
        return original_buy(self, *args, **kwargs)

    monkeypatch.setattr(Engine, "buy", spy_buy)
    result = run_backtest(
        test_db,
        config=_config(registry, [symbol]),
        registry=registry,
        start=trade_day,
        end=run_end,
        run_id="R-PIT-LATE-ST",
    )

    day_cards = [row for row in seen_cards if row[0] == trade_day]
    assert day_cards == [(trade_day, symbol, False, False, False)]
    fills = EngineStore.load_fills(test_db, result["run_id"])
    buys = [fill for fill in fills if fill["side"] == "buy"]
    assert [(fill["fill_date"], fill["symbol"]) for fill in buys] == [
        (trade_day.isoformat(), symbol)
    ]


def test_classification_revision_keeps_2020_value_visible_in_2021_run(
    test_db, registry
):
    """2025 新分类覆盖当前快照后，2021 回测仍须使用 2020 旧分类。"""
    symbol = "600002.SS"
    _write_symbol(
        test_db,
        symbol,
        ["2021-01-04", "2021-01-05"],
        [10.0, 10.0],
        category_l2="2020旧值",
        known_at="2020-01-01 00:00:00",
    )
    test_db.save_instrument_metadata(
        [
            {
                "symbol": symbol,
                "category_l2": "2025新值",
                "known_at": "2025-01-01 00:00:00",
            }
        ]
    )

    result = run_backtest(
        test_db,
        config=_config(registry, [symbol], category="2020旧值"),
        registry=registry,
        start=date(2021, 1, 4),
        end=date(2021, 1, 5),
        run_id="R-PIT-CLASSIFICATION-REVISION",
    )
    fills = EngineStore.load_fills(test_db, result["run_id"])
    assert [(fill["fill_date"], fill["side"], fill["symbol"]) for fill in fills] == [
        ("2021-01-04", "buy", symbol)
    ]

def test_real_sell_fill_uses_trade_date_stamp_tax(
    test_db, registry, year, days, expected_rate
):
    symbol = f"60{year:04d}.SS"[-9:]
    _write_symbol(test_db, symbol, days, [10.0, 10.0])
    result = run_backtest(
        test_db,
        config=_config(registry, [symbol], exit_date=days[1]),
        registry=registry,
        start=date.fromisoformat(days[0]),
        end=date.fromisoformat(days[1]),
        run_id=f"R-PIT-STAMP-{year}",
    )
    fills = EngineStore.load_fills(test_db, result["run_id"])
    sells = [fill for fill in fills if fill["side"] == "sell"]
    assert len(sells) == 1
    sell = sells[0]
    assert sell["fill_date"] == days[1]
    expected_tax = sell["fill_price"] * sell["quantity"] * expected_rate
    assert expected_tax > 0
    assert sell["stamp_tax"] == pytest.approx(expected_tax)
    assert sell["fee_total"] == pytest.approx(sell["commission"] + expected_tax)


test_real_sell_fill_uses_trade_date_stamp_tax = pytest.mark.parametrize(
    ("year", "days", "expected_rate"),
    [
        (2015, ("2015-01-05", "2015-01-06"), 0.001),
        (2024, ("2024-01-04", "2024-01-05"), 0.0005),
    ],
)(test_real_sell_fill_uses_trade_date_stamp_tax)


def test_delisting_terminal_is_resolved_even_without_any_later_bar(
    test_db, registry, settlement_policy
):
    """行情在退市日停止，但 run_end 在其后：不能以最后价永久 ffill。"""
    symbol = "600003.SS"
    run_id = f"R-PIT-DELIST-{settlement_policy}"
    _write_symbol(
        test_db,
        symbol,
        ["2020-12-30", "2020-12-31"],
        [10.0, 10.0],
        delist_date="2020-12-31",
        list_status="D",
        enabled=0,
    )
    kwargs = dict(
        db=test_db,
        config=_config(registry, [symbol]),
        registry=registry,
        start=date(2020, 12, 30),
        end=date(2021, 1, 4),
        run_id=run_id,
        run_params={"settlement_policy": settlement_policy},
    )
    if settlement_policy == "terminal_unresolved":
        with pytest.raises(BacktestError, match="terminal_unresolved"):
            run_backtest(**kwargs)
        run = EngineStore.get_run(test_db, run_id)
        assert run is not None
        assert run["status"] == "failed"
        assert "terminal_unresolved" in run["error"]
        return

    result = run_backtest(**kwargs)
    assert result["terminal_events"] == [
        {
            "status": "terminal_write_off",
            "date": "2021-01-04",
            "symbols": [symbol],
            "cash_proceeds": 0.0,
        }
    ]
    assert result["daily_nav"][-1]["date"] == "2021-01-04"
    assert result["daily_nav"][-1]["positions_value"] == 0.0
    assert EngineStore.get_run(test_db, run_id)["status"] == "finished"


test_delisting_terminal_is_resolved_even_without_any_later_bar = (
    pytest.mark.parametrize(
        "settlement_policy", ["terminal_unresolved", "write_off"]
    )(test_delisting_terminal_is_resolved_even_without_any_later_bar)
)


def test_minimal_legacy_schema_upgrades_and_legacy_fills_remain_readable(tmp_path):
    """最小存量库：新增 PIT 列/表，旧 fills 缺列迁移后仍可由 Store 联读。"""
    path = tmp_path / "minimal-legacy.db"
    raw = sqlite3.connect(path)
    raw.executescript(
        """
        CREATE TABLE instrument_metadata (
            symbol TEXT PRIMARY KEY,
            name TEXT,
            category_l1 TEXT,
            category_l2 TEXT,
            category_l3 TEXT,
            factor_tags TEXT,
            region_tag TEXT,
            priority_l1 INTEGER,
            priority_l2 INTEGER,
            priority_l3 INTEGER,
            sort_order INTEGER,
            source TEXT
        );
        CREATE TABLE stock_st_daily (
            symbol TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            PRIMARY KEY (symbol, trade_date)
        );
        CREATE TABLE engine_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            decision_date TEXT NOT NULL,
            target_fill_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL,
            order_type TEXT NOT NULL DEFAULT 'tail_market',
            intent_type TEXT NOT NULL,
            intent_value REAL NOT NULL,
            source TEXT NOT NULL DEFAULT 'signal',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(run_id, order_id)
        );
        CREATE TABLE engine_fills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            fill_date TEXT NOT NULL,
            base_price REAL NOT NULL,
            slippage_base REAL NOT NULL DEFAULT 0,
            slippage_tail REAL NOT NULL DEFAULT 0,
            fill_price REAL NOT NULL,
            quantity INTEGER NOT NULL,
            commission REAL NOT NULL DEFAULT 0,
            stamp_tax REAL NOT NULL DEFAULT 0,
            fee_total REAL NOT NULL DEFAULT 0,
            cash_after REAL NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        INSERT INTO engine_orders (
            id, run_id, order_id, decision_date, target_fill_date, symbol, side,
            order_type, intent_type, intent_value, source, status
        ) VALUES (
            3, 'R-LEGACY', 'O-LEGACY', '2015-01-05', '2015-01-05',
            '600000.SS', 'sell', 'tail_market', 'quantity', 1000, 'signal', 'filled'
        );
        INSERT INTO engine_fills (
            id, run_id, order_id, symbol, fill_date, base_price, slippage_base,
            slippage_tail, fill_price, quantity, commission, stamp_tax, fee_total,
            cash_after
        ) VALUES (
            7, 'R-LEGACY', 'O-LEGACY', '600000.SS', '2015-01-05', 10.0, 0.0,
            0.0, 10.0, 1000, 5.0, 10.0, 15.0, 9985.0
        );
        """
    )
    raw.commit()
    raw.close()

    db = Database(path)
    Database(path)  # 增量升级必须幂等。
    with db.connect() as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"instrument_metadata_history", "stock_st_coverage"} <= tables
        metadata_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(instrument_metadata)")
        }
        st_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(stock_st_daily)")
        }
        fill_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(engine_fills)")
        }
    assert {"asset_type", "list_status", "start_date", "delist_date", "known_at"} <= metadata_columns
    assert {"known_at", "source", "data_version"} <= st_columns
    assert {"reason", "module_ref"} <= fill_columns

    fills = EngineStore.load_fills(db, "R-LEGACY")
    assert len(fills) == 1
    fill = fills[0]
    assert (fill["id"], fill["order_id"], fill["side"]) == (7, "O-LEGACY", "sell")
    assert (fill["quantity"], fill["stamp_tax"], fill["fee_total"]) == (1000, 10.0, 15.0)
    assert fill["reason"] == fill["module_ref"] == ""
    assert fill["order_reason"] == fill["order_module_ref"] == ""
