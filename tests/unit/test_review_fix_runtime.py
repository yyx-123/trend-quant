"""Regression coverage for review fixes in the real portfolio runtime paths.

All cases use synthetic 2024 bars and the isolated ``test_db`` fixture.  No
research experiment, production database, or holdout window is involved.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, time

import numpy as np
import pandas as pd
import pytest

from engine.models import ExitOrderIntent
from engine.store import EngineStore
from portfolio import library
from portfolio.backtester import run_backtest
from portfolio.live import generate_daily_list, reconcile_daily_list
from portfolio.registry import ModuleSpec, fresh_registry
from portfolio.slots import register_builtin_modules
from portfolio.slots.execution import TailSessionExecution
from portfolio.slots.portfolio_risk import PortfolioExitDecision
from portfolio.slots.signal import SignalEvent
from portfolio.strategy import parse_strategy_config

pytestmark = pytest.mark.integration


class ReviewPortfolioExitGate:
    """Deterministic full-position exits, optionally restricted to symbols."""

    def __init__(self, params):
        self.exit_date = str(params["exit_date"])
        self.symbols = {str(s).upper() for s in (params.get("symbols") or [])}
        self.halt_new = bool(params.get("halt_new", False))
        self.reason = str(params.get("reason") or "review_portfolio_exit")

    def admit(self, ctx, intents, pending_exits):
        return intents

    def evaluate_exits(self, ctx):
        if ctx.date.isoformat() != self.exit_date:
            return PortfolioExitDecision()
        symbols = self.symbols or set(ctx.account.positions)
        return PortfolioExitDecision(
            exits=[
                ExitOrderIntent(
                    symbol=symbol, decision_date=ctx.date, fill_mode="tail",
                    source="portfolio", reason=self.reason,
                )
                for symbol in sorted(symbols)
            ],
            halt_new=self.halt_new,
            reason=self.reason,
            risk_state={"triggered": True},
        )


class ReviewStop:
    """A stop exit for one symbol, used to exercise source priority."""

    def __init__(self, params):
        self.exit_date = str(params["exit_date"])
        self.symbol = str(params["symbol"]).upper()

    def estimate_stop(self, ctx, symbol):
        return None

    def init_stop(self, ctx, fill):
        return None

    def evaluate(self, ctx, position):
        if ctx.date.isoformat() != self.exit_date or position.symbol != self.symbol:
            return None
        return ExitOrderIntent(
            symbol=position.symbol, decision_date=ctx.date, fill_mode="tail",
            source="stop", reason="stop_priority",
        )


class ReviewEntryAndExitSignal:
    """Always-entry plus dated exits for a configurable symbol subset."""

    def __init__(self, params):
        self.exit_date = str(params["exit_date"])
        self.exit_symbols = {str(s).upper() for s in params["exit_symbols"]}

    def scan(self, ctx, members):
        events = [
            SignalEvent(
                symbol=member.symbol, kind="entry", date=ctx.date,
                meta={"reason": "review_entry", "event_date": ctx.date.isoformat()},
            )
            for member in members
        ]
        if ctx.date.isoformat() == self.exit_date:
            events.extend(
                SignalEvent(
                    symbol=member.symbol, kind="exit", date=ctx.date,
                    meta={"reason": "signal_priority"},
                )
                for member in members if member.symbol in self.exit_symbols
            )
        return events


class ReviewRotationExecution(TailSessionExecution):
    """Dated rotation exits for every current holding."""

    def __init__(self, params):
        super().__init__(params)
        self.exit_date = str(params["exit_date"])

    def rotation_policy(self, ctx, candidates, holdings):
        if ctx.date.isoformat() != self.exit_date:
            return []
        return [
            ExitOrderIntent(
                symbol=symbol, decision_date=ctx.date, fill_mode="tail",
                source="rotation", reason="rotation_only",
            )
            for symbol in holdings
        ]


@pytest.fixture
def registry():
    reg = fresh_registry()
    register_builtin_modules(reg)
    reg.register(ModuleSpec(
        slot="portfolio_risk", name="review_portfolio_exit", version=1,
        factory=ReviewPortfolioExitGate,
        params_schema={
            "exit_date": {"type": "string", "required": True},
            "symbols": {"type": "list"},
            "halt_new": {"type": "boolean", "default": False},
            "reason": {"type": "string", "default": "review_portfolio_exit"},
        },
    ))
    return reg


def _register_four_source_modules(registry):
    registry.register(ModuleSpec(
        slot="position_risk", name="review_stop", version=1, factory=ReviewStop,
        params_schema={
            "exit_date": {"type": "string", "required": True},
            "symbol": {"type": "string", "required": True},
        },
    ))
    registry.register(ModuleSpec(
        slot="signal", name="review_entry_exit", version=1,
        factory=ReviewEntryAndExitSignal,
        params_schema={
            "exit_date": {"type": "string", "required": True},
            "exit_symbols": {"type": "list", "required": True},
        },
    ))
    registry.register(ModuleSpec(
        slot="execution", name="review_rotation", version=1,
        factory=ReviewRotationExecution,
        params_schema={
            "exit_date": {"type": "string", "required": True},
            "slippage_base": {"type": "number", "default": 0.0},
            "slippage_tail": {"type": "number", "default": 0.0},
        },
    ))


def _days():
    # 2024-03-01, 03-04 ... 03-18: contains both weekly and monthly boundaries.
    return pd.bdate_range("2024-03-01", periods=12)


def _write_symbol(db, symbol, days, closes):
    values = np.asarray(closes, dtype=float)
    valid = np.isfinite(values)
    dates = days[valid]
    close = values[valid]
    frame = pd.DataFrame({
        "time": dates, "open": close, "high": close, "low": close, "close": close,
        "volume": np.full(len(close), 1_000_000), "amount": close * 1_000_000,
    })
    for mode in ("qfq", "raw"):
        db.save_market_data(symbol, frame, price_mode=mode)
    db.save_instrument_metadata([{
        "symbol": symbol, "name": symbol, "enabled": 1, "asset_type": "etf",
    }])


def _config(registry, symbols, *, gates=None, position_risk=None, execution=None,
            signal=None, slots=None):
    return parse_strategy_config({
        "name": "review-runtime-regression",
        "universe": {"module": "static_list@1", "params": {"symbols": list(symbols)}},
        "signal": signal or {"module": "always_entry@1", "params": {}},
        "rank": {"module": "by_freshness@1", "params": {}},
        "sizing": {"module": "fixed_slots@1", "params": {
            "slots": slots or len(symbols),
        }},
        "portfolio_risk": gates or [],
        "position_risk": position_risk or {"module": "none@1", "params": {}},
        "execution": execution or {"module": "tail_session@1", "params": {
            "slippage_base": 0.0, "slippage_tail": 0.0,
        }},
    }, registry)


def _exit_gate(exit_day, *, halt_new=False, symbols=None, reason="review_portfolio_exit"):
    params = {
        "exit_date": exit_day.isoformat(), "halt_new": halt_new, "reason": reason,
    }
    if symbols is not None:
        params["symbols"] = list(symbols)
    return {"module": "review_portfolio_exit@1", "params": params}


def _seed_version(db, registry, config, strategy_id="review-runtime"):
    library.ensure_strategy(db, strategy_id)
    return library.add_version(db, strategy_id, config)


def _user(db):
    return db.create_user("review-runtime-user", "pass12345")


def _as_of(day, hour=15):
    return datetime.combine(day, time(hour, 30))


def _stored_target(db, revision_id):
    with db.connect() as conn:
        row = conn.execute(
            "SELECT target_json FROM portfolio_live_list_revisions WHERE revision_id=?",
            (revision_id,),
        ).fetchone()
    assert row is not None
    return json.loads(row["target_json"])


@pytest.mark.parametrize("freq,start_idx,exit_idx", [
    ("weekly", 1, 3),    # Wednesday is not the first trading day of its week.
    ("monthly", 0, 1),   # Monday remains in the same month as Friday.
])
def test_portfolio_exit_runs_on_weekly_monthly_non_action_days(
    test_db, registry, freq, start_idx, exit_idx,
):
    days = _days()
    _write_symbol(test_db, "AAA.SS", days, [10.0] * len(days))
    exit_day = days[exit_idx].date()
    previous_day = days[exit_idx - 1].date()
    if freq == "weekly":
        assert previous_day.isocalendar()[:2] == exit_day.isocalendar()[:2]
    else:
        assert (previous_day.year, previous_day.month) == (exit_day.year, exit_day.month)

    config = _config(
        registry, ["AAA.SS"], gates=[_exit_gate(exit_day, reason="off_action_exit")],
        execution={"module": "tail_session@1", "params": {
            "slippage_base": 0.0, "slippage_tail": 0.0,
            "action_gate": {"freq": freq},
        }},
        slots=1,
    )
    result = run_backtest(
        test_db, config=config, registry=registry,
        start=days[start_idx].date(), end=days[4].date(), store=False,
    )

    buys = [t for t in result["trades"] if t["side"] == "buy"]
    sells = [t for t in result["trades"] if t["side"] == "sell"]
    assert [t["date"] for t in buys] == [days[start_idx].date()]
    assert [t["date"] for t in sells] == [exit_day]
    assert sells[0]["reason"] == "off_action_exit"
    assert not [t for t in buys if t["date"] == exit_day]


def test_run_backtest_deduplicates_all_four_exit_sources_in_priority_order(
    test_db, registry,
):
    _register_four_source_modules(registry)
    days = _days()
    symbols = ["AAA.SS", "BBB.SS", "CCC.SS", "DDD.SS"]
    for symbol in symbols:
        _write_symbol(test_db, symbol, days, [10.0] * len(days))
    exit_day = days[2].date()
    config = _config(
        registry, symbols,
        gates=[_exit_gate(
            exit_day, symbols=symbols[:3], reason="portfolio_priority",
        )],
        position_risk={"module": "review_stop@1", "params": {
            "exit_date": exit_day.isoformat(), "symbol": "AAA.SS",
        }},
        signal={"module": "review_entry_exit@1", "params": {
            "exit_date": exit_day.isoformat(), "exit_symbols": symbols[:2],
        }},
        execution={"module": "review_rotation@1", "params": {
            "exit_date": exit_day.isoformat(),
            "slippage_base": 0.0, "slippage_tail": 0.0,
        }},
    )
    result = run_backtest(
        test_db, config=config, registry=registry,
        start=days[0].date(), end=exit_day, store=True,
    )

    sell_orders = [
        row for row in EngineStore.load_orders(test_db, result["run_id"])
        if row["side"] == "sell"
    ]
    assert len(sell_orders) == 4, "each held symbol must produce exactly one sell order"
    actual = {row["symbol"]: row for row in sell_orders}
    expected = {
        "AAA.SS": ("stop", "stop_priority", "review_stop@1"),
        "BBB.SS": ("signal", "signal_priority", "review_entry_exit@1"),
        "CCC.SS": ("portfolio", "portfolio_priority", "review_portfolio_exit@1"),
        "DDD.SS": ("rotation", "rotation_only", "review_rotation@1"),
    }
    assert set(actual) == set(expected)
    for symbol, (source, reason, module_ref) in expected.items():
        assert actual[symbol]["source"] == source
        assert actual[symbol]["reason"] == reason
        assert actual[symbol]["module_ref"] == module_ref
    assert len([t for t in result["trades"] if t["side"] == "sell"]) == 4
    assert result["unfilled"] == []


def test_live_exit_all_halt_new_and_target_json_reason_module_ref(test_db, registry):
    days = _days()
    symbols = ["AAA.SS", "BBB.SS", "CCC.SS"]
    for symbol in symbols:
        _write_symbol(test_db, symbol, days, [10.0] * len(days))
    exit_day = days[2].date()
    config = _config(
        registry, symbols,
        gates=[_exit_gate(exit_day, halt_new=True, reason="review_exit_all")],
    )
    version = _seed_version(test_db, registry, config)
    user = _user(test_db)

    entry_target = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=_as_of(days[1].date()), initial_capital=1_000_000, registry=registry,
    )
    assert {item["symbol"] for item in entry_target["buys"]} == set(symbols)
    persisted_entry = _stored_target(test_db, entry_target["revision_id"])
    assert persisted_entry["buys"]
    for item in persisted_entry["buys"]:
        assert item["reason"] == "signal_entry"
        assert item["module_ref"] == "always_entry@1"

    # Only A/B were actually executed; C remains a fresh entry candidate on the
    # exit day, so an empty buy list proves halt_new rather than a lack of events.
    for symbol in symbols[:2]:
        test_db.create_manual_trade(
            user["id"], symbol, days[1].date().isoformat(), 10.0, 1000,
            live_revision_id=entry_target["revision_id"],
        )
    exit_target = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=_as_of(exit_day), initial_capital=1_000_000, registry=registry,
    )

    assert {item["symbol"] for item in exit_target["sells"]} == set(symbols[:2])
    assert all(item["executable"] for item in exit_target["sells"])
    assert exit_target["buys"] == []
    assert exit_target["target_holdings"] == []
    persisted_exit = _stored_target(test_db, exit_target["revision_id"])
    assert persisted_exit["sells"]
    for item in persisted_exit["sells"]:
        assert item["reason"] == "review_exit_all"
        assert item["module_ref"] == "review_portfolio_exit@1"


@pytest.mark.parametrize("blocked_reason", ["limit_down", "suspended"])
def test_run_backtest_slot_limit_does_not_release_blocked_position(
    test_db, registry, blocked_reason,
):
    days = _days()
    blocked_day = days[2].date()
    a_closes = [10.0] * len(days)
    a_closes[2] = 9.0 if blocked_reason == "limit_down" else np.nan
    _write_symbol(test_db, "AAA.SS", days, a_closes)
    _write_symbol(test_db, "BBB.SS", days, [10.0] * len(days))
    config = _config(
        registry, ["AAA.SS", "BBB.SS"],
        gates=[
            _exit_gate(blocked_day, reason="blocked_exit"),
            {"module": "slot_limit@1", "params": {"max_positions": 1}},
        ],
        slots=1,
    )
    result = run_backtest(
        test_db, config=config, registry=registry,
        start=days[0].date(), end=days[3].date(), store=False,
    )

    assert any(
        t["side"] == "buy" and t["symbol"] == "AAA.SS" and t["date"] == days[0].date()
        for t in result["trades"]
    )
    assert any(
        row["symbol"] == "AAA.SS" and row["date"] == blocked_day.isoformat()
        and row["reason"] == blocked_reason
        for row in result["unfilled"]
    )
    assert not [
        t for t in result["trades"]
        if t["side"] == "buy" and t["symbol"] == "BBB.SS" and t["date"] == blocked_day
    ]
    assert any(
        row["date"] == blocked_day.isoformat() and row["gate"] == "slot_limit"
        and row["symbol"] == "BBB.SS"
        for row in result["gate_log"]
    )
    # On the next session the pending exit really fills; only then may B use the slot.
    assert any(
        t["side"] == "sell" and t["symbol"] == "AAA.SS" and t["date"] == days[3].date()
        for t in result["trades"]
    )
    assert any(
        t["side"] == "buy" and t["symbol"] == "BBB.SS" and t["date"] == days[3].date()
        for t in result["trades"]
    )


@pytest.mark.parametrize("blocked_reason", ["limit_down", "suspended"])
def test_live_slot_limit_does_not_release_blocked_position(
    test_db, registry, blocked_reason,
):
    days = _days()
    blocked_day = days[2].date()
    a_closes = [10.0] * len(days)
    a_closes[2] = 9.0 if blocked_reason == "limit_down" else np.nan
    _write_symbol(test_db, "AAA.SS", days, a_closes)
    _write_symbol(test_db, "BBB.SS", days, [10.0] * len(days))
    config = _config(
        registry, ["AAA.SS", "BBB.SS"],
        gates=[
            _exit_gate(blocked_day, reason="live_blocked_exit"),
            {"module": "slot_limit@1", "params": {"max_positions": 1}},
        ],
        slots=1,
    )
    version = _seed_version(test_db, registry, config)
    user = _user(test_db)
    test_db.create_manual_trade(
        user["id"], "AAA.SS", days[1].date().isoformat(), 10.0, 1000,
    )

    target = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=_as_of(blocked_day), initial_capital=100_000, registry=registry,
    )

    assert len(target["sells"]) == 1
    sell = target["sells"][0]
    assert sell["symbol"] == "AAA.SS" and sell["executable"] is False
    assert sell["reason"] == "live_blocked_exit"
    assert sell["module_ref"] == "review_portfolio_exit@1"
    tradability_key = {"limit_down": "is_limit_down", "suspended": "suspended"}[blocked_reason]
    assert sell["tradability"][tradability_key] is True
    assert target["buys"] == [], "an unsellable A position must not free a slot for B"
    assert target["target_holdings"] == ["AAA.SS"]
    assert target["cash_est"] == pytest.approx(90_000.0)
    assert any(
        row["gate"] == "slot_limit" and row["symbol"] == "BBB.SS"
        for row in target["gate_log"]
    )


@pytest.mark.parametrize("revision_mode", ["blank", "wrong", "matching"])
def test_reconcile_revision_identity_controls_slippage_samples(
    test_db, registry, revision_mode,
):
    days = _days()
    list_day = days[2].date()
    for symbol in ("AAA.SS", "BBB.SS"):
        _write_symbol(test_db, symbol, days, [10.0] * len(days))
    config = _config(
        registry, ["AAA.SS", "BBB.SS"],
        gates=[_exit_gate(list_day, reason="revision_exit")],
    )
    version = _seed_version(test_db, registry, config)
    user = _user(test_db)
    held = test_db.create_manual_trade(
        user["id"], "AAA.SS", days[1].date().isoformat(), 10.0, 1000,
    )
    target = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=_as_of(list_day), initial_capital=100_000, registry=registry,
    )
    buy = next(item for item in target["buys"] if item["symbol"] == "BBB.SS")
    sell = next(item for item in target["sells"] if item["symbol"] == "AAA.SS")
    actual_revision = {
        "blank": None, "wrong": "LR-not-the-current-revision",
        "matching": target["revision_id"],
    }[revision_mode]
    test_db.create_manual_trade(
        user["id"], "BBB.SS", list_day.isoformat(), buy["ref_price"] * 1.01, buy["qty"],
        live_revision_id=actual_revision,
    )
    test_db.close_manual_trade(
        held["id"], list_day.isoformat(), sell["ref_price"] * 0.99,
        live_revision_id=actual_revision,
    )

    result = reconcile_daily_list(
        test_db, list_date=list_day.isoformat(), strategy_version_id=version["id"],
        user_id=user["id"], revision_id=target["revision_id"],
    )
    if revision_mode == "matching":
        assert result["revision_mismatches"] == []
        assert result["calibration_sample_excluded"] is False
        assert result["missing_buys"] == [] and result["missing_sells"] == []
        assert len(result["price_diffs"]) == 2
        assert result["mean_abs_diff_pct"] == pytest.approx(0.01, abs=1e-5)
    else:
        assert {row["side"] for row in result["revision_mismatches"]} == {"buy", "sell"}
        assert all(
            row["actual_revision_id"] == actual_revision
            for row in result["revision_mismatches"]
        )
        assert result["calibration_sample_excluded"] is True
        assert result["price_diffs"] == []
        assert result["mean_abs_diff_pct"] is None
        assert result["missing_buys"] == ["BBB.SS"]
        assert result["missing_sells"] == ["AAA.SS"]


def test_repeated_live_revisions_form_chain_and_reject_delete(test_db, registry):
    days = _days()
    _write_symbol(test_db, "AAA.SS", days, [10.0] * len(days))
    version = _seed_version(test_db, registry, _config(registry, ["AAA.SS"]))
    user = _user(test_db)
    targets = [
        generate_daily_list(
            test_db, strategy_version_id=version["id"], user_id=user["id"],
            as_of=_as_of(days[2].date()), initial_capital=100_000, registry=registry,
        )
        for _ in range(3)
    ]

    revision_ids = [target["revision_id"] for target in targets]
    assert len(set(revision_ids)) == 3
    with test_db.connect() as conn:
        rows = {
            row["revision_id"]: row
            for row in conn.execute(
                "SELECT * FROM portfolio_live_list_revisions WHERE strategy_version_id=?",
                (version["id"],),
            ).fetchall()
        }
    assert len(rows) == 3
    assert rows[revision_ids[0]]["supersedes_revision_id"] is None
    assert rows[revision_ids[1]]["supersedes_revision_id"] == revision_ids[0]
    assert rows[revision_ids[2]]["supersedes_revision_id"] == revision_ids[1]

    with test_db.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute(
                "DELETE FROM portfolio_live_list_revisions WHERE revision_id=?",
                (revision_ids[1],),
            )
    with test_db.connect() as conn:
        remaining = conn.execute(
            "SELECT COUNT(*) AS n FROM portfolio_live_list_revisions WHERE strategy_version_id=?",
            (version["id"],),
        ).fetchone()["n"]
    assert remaining == 3
