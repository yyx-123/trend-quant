"""P0-C：组合旧仓退出、去重、pending 与来源持久化。"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import numpy as np
import pytest

from engine.models import Account, ExitOrderIntent, Position
from portfolio.context import AccountView
from portfolio.registry import ModuleSpec, fresh_registry
from portfolio.slots import register_builtin_modules

pytestmark = pytest.mark.unit


class DatedPortfolioExitGate:
    def __init__(self, params):
        self.exit_date = str(params.get("exit_date") or "")
        self.halt_new = bool(params.get("halt_new", False))
        self.symbols = params.get("symbols") or []

    def admit(self, ctx, intents, pending_exits):
        return intents

    def evaluate_exits(self, ctx):
        from portfolio.slots.portfolio_risk import PortfolioExitDecision

        if ctx.date.isoformat() != self.exit_date:
            return PortfolioExitDecision()
        symbols = self.symbols or sorted(ctx.account.positions)
        return PortfolioExitDecision(
            exits=[ExitOrderIntent(s, ctx.date, fill_mode="tail", reason="dated_portfolio_exit") for s in symbols],
            halt_new=self.halt_new, reason="dated_portfolio_exit",
            risk_state={"triggered": True},
        )


@pytest.fixture
def registry():
    reg = fresh_registry()
    register_builtin_modules(reg)
    reg.register(ModuleSpec(
        slot="portfolio_risk", name="dated_portfolio_exit", version=1,
        factory=DatedPortfolioExitGate,
        params_schema={
            "exit_date": {"type": "string", "required": True},
            "halt_new": {"type": "boolean", "default": False},
            "symbols": {"type": "list"},
        },
    ))
    return reg


def _position(symbol):
    return Position(symbol, 100, 100, 10.0, date(2023, 1, 2), 10.0)


def _ctx(symbols=("A", "B", "C")):
    account = Account(cash=1000.0)
    for symbol in symbols:
        account.positions[symbol] = _position(symbol)
    return SimpleNamespace(
        date=date(2023, 1, 10), account=AccountView(account, {s: 10.0 for s in symbols}),
        params={"_meta_map": {}}, gate_log=[],
    )


def test_stop_signal_portfolio_rotation_order_and_pre_dedup():
    from portfolio.backtester import evaluate_exits, merge_exit_intents

    ctx = _ctx()

    class Stop:
        def evaluate(self, ctx, position):
            if position.symbol == "A":
                return ExitOrderIntent("A", ctx.date, fill_mode="tail", source="stop", reason="stop_a")
            return None

    class Exits:
        def evaluate_exits(self, ctx):
            from portfolio.slots.portfolio_risk import PortfolioExitDecision

            return PortfolioExitDecision(exits=[
                ExitOrderIntent("A", ctx.date, fill_mode="tail"),
                ExitOrderIntent("B", ctx.date, fill_mode="tail"),
            ], reason="portfolio_ab")

    spec = SimpleNamespace(key="dated_portfolio_exit@1")
    modules = {
        "universe": None, "signal": None, "position_risk": Stop(), "execution": None,
        "portfolio_risk": [(spec, Exits())],
    }
    stop, signal, portfolio, rotation, events = evaluate_exits(ctx, modules=modules, panel=None, t_idx=0)
    merged = merge_exit_intents([stop, signal, portfolio, rotation], set(ctx.account.positions))
    assert [i.symbol for i in merged] == ["A", "B"]
    assert merged[0].reason == "stop_a"
    assert merged[1].source == "portfolio"
    assert merged[1].module_ref == "dated_portfolio_exit@1"


def test_exit_all_covers_holdings_outside_universe_and_rejects_nonholding():
    from portfolio.backtester import evaluate_exits

    ctx = _ctx(("OLD-A", "OLD-B"))
    gate = DatedPortfolioExitGate({"exit_date": "2023-01-10"})
    modules = {
        "universe": None, "signal": None, "position_risk": None, "execution": None,
        "portfolio_risk": [(SimpleNamespace(key="dated_portfolio_exit@1"), gate)],
    }
    _s, _sig, portfolio, _r, _e = evaluate_exits(ctx, modules=modules, panel=None, t_idx=0)
    assert [i.symbol for i in portfolio] == ["OLD-A", "OLD-B"]

    bad = DatedPortfolioExitGate({"exit_date": "2023-01-10", "symbols": ["NOT-HELD"]})
    modules["portfolio_risk"] = [(SimpleNamespace(key="dated_portfolio_exit@1"), bad)]
    with pytest.raises(ValueError, match="not held"):
        evaluate_exits(ctx, modules=modules, panel=None, t_idx=0)
    assert any(g["reason"] == "portfolio_exit_not_held" for g in ctx.gate_log)


def test_halt_new_short_circuits_before_action_rank_and_sizing():
    from portfolio.backtester import select_entries

    class Forbidden:
        def __getattr__(self, name):
            raise AssertionError(f"must not call {name}")

    ranked, admitted = select_entries(
        _ctx(), modules={"execution": Forbidden(), "rank": Forbidden(), "sizing": Forbidden()},
        events=[], exited_symbols={"A"}, portfolio_halt_new=True,
    )
    assert ranked == [] and admitted == []


def test_portfolio_exit_runs_on_non_action_day():
    from portfolio.backtester import evaluate_exits

    ctx = _ctx(("B",))
    execution = SimpleNamespace(rotation_policy=lambda *args: [])
    gate = DatedPortfolioExitGate({"exit_date": "2023-01-10"})
    modules = {
        "universe": None, "signal": None, "position_risk": None, "execution": execution,
        "portfolio_risk": [(SimpleNamespace(key="dated_portfolio_exit@1"), gate)],
    }
    _s, _sig, portfolio, _r, _e = evaluate_exits(ctx, modules=modules, panel=None, t_idx=0)
    assert [i.symbol for i in portfolio] == ["B"]


def _write_market(db, symbols=("AAA.SS", "BBB.SS"), n=12):
    import pandas as pd

    days = pd.bdate_range("2023-01-02", periods=n)
    for symbol in symbols:
        close = np.full(n, 10.0)
        close[5] = 9.0
        close[6:] = 9.0
        frame = pd.DataFrame({
            "time": days, "open": close, "high": close, "low": close, "close": close,
            "volume": np.full(n, 1e6), "amount": np.full(n, 1e7),
        })
        for mode in ("qfq", "raw"):
            db.save_market_data(symbol, frame, price_mode=mode)
        db.save_instrument_metadata([{
            "symbol": symbol, "name": symbol, "enabled": 1, "asset_type": "etf",
        }])
    return days


def _config(registry, exit_date, *, halt_new=False):
    from portfolio.strategy import parse_strategy_config

    return parse_strategy_config({
        "name": "portfolio-exit",
        "universe": {"module": "static_list@1", "params": {"symbols": ["AAA.SS", "BBB.SS"]}},
        "signal": {"module": "always_entry@1", "params": {}},
        "rank": {"module": "by_freshness@1", "params": {}},
        "sizing": {"module": "fixed_slots@1", "params": {"slots": 2}},
        "portfolio_risk": [{"module": "dated_portfolio_exit@1", "params": {
            "exit_date": exit_date, "halt_new": halt_new,
        }}],
        "position_risk": {"module": "none@1", "params": {}},
        "execution": {"module": "tail_session@1", "params": {
            "slippage_base": 0.0, "slippage_tail": 0.0,
        }},
    }, registry)


@pytest.mark.integration
def test_unfilled_portfolio_exit_stays_pending_and_metadata_reaches_fill(test_db, registry):
    from portfolio.backtester import run_backtest
    from engine.store import EngineStore

    days = _write_market(test_db)
    exit_day = days[5].date().isoformat()
    result = run_backtest(
        test_db, config=_config(registry, exit_day), registry=registry,
        start=days[0].date(), end=days[-1].date(), store=True,
    )
    assert any(u["date"] == exit_day and u["reason"] == "limit_down" for u in result["unfilled"])
    assert not [t for t in result["trades"] if t["side"] == "sell" and t["date"].isoformat() == exit_day]
    sells = [t for t in result["trades"] if t["side"] == "sell"]
    assert sells and all(t["date"].isoformat() == days[6].date().isoformat() for t in sells[:2])
    assert all(t["source"] == "portfolio" for t in sells[:2])
    assert all(t["reason"] == "dated_portfolio_exit" for t in sells[:2])
    assert all(t["module_ref"] == "dated_portfolio_exit@1" for t in sells[:2])

    fills = [f for f in EngineStore.load_fills(test_db, result["run_id"]) if f["side"] == "sell"]
    assert fills and all(f["reason"] == "dated_portfolio_exit" for f in fills[:2])
    assert fills and all(f["module_ref"] == "dated_portfolio_exit@1" for f in fills[:2])
    with test_db.connect() as conn:
        orders = conn.execute(
            "SELECT * FROM engine_orders WHERE run_id=? AND source='portfolio'",
            (result["run_id"],),
        ).fetchall()
    assert orders and all(o["reason"] == "dated_portfolio_exit" for o in orders)
    assert result["round_trips"]
    assert all(rt["exit_reason"] == "dated_portfolio_exit" for rt in result["round_trips"])
    assert all(rt["exit_order_id"] for rt in result["round_trips"])
    from portfolio.reports import pair_round_trips

    report_rounds = pair_round_trips(EngineStore.load_fills(test_db, result["run_id"]))
    assert report_rounds
    assert all(rt["exit_reason"] == "dated_portfolio_exit" for rt in report_rounds)
    assert all(rt["exit_module_ref"] == "dated_portfolio_exit@1" for rt in report_rounds)


@pytest.mark.integration
def test_halt_new_prevents_same_day_reentry_after_portfolio_liquidation(test_db, registry):
    from portfolio.backtester import run_backtest

    days = _write_market(test_db)
    # 用非跌停日触发，确保全部真实卖出并释放现金。
    exit_day = days[4].date().isoformat()
    result = run_backtest(
        test_db, config=_config(registry, exit_day, halt_new=True), registry=registry,
        start=days[0].date(), end=days[4].date(), store=False,
    )
    assert len([t for t in result["trades"] if t["side"] == "sell" and t["date"].isoformat() == exit_day]) == 2
    assert not [t for t in result["trades"] if t["side"] == "buy" and t["date"].isoformat() == exit_day]


def test_live_shadow_does_not_release_limit_down_position_cash():
    from engine.matcher import TradabilityCard
    from portfolio.live import build_shadow_account

    account = Account(cash=100.0)
    account.positions["A"] = _position("A")
    day = date(2023, 1, 10)
    shadow, executable = build_shadow_account(
        account, exited={"A"}, close_prices={"A": 9.0},
        cards={(day, "A"): TradabilityCard(is_limit_down=True)}, day=day,
    )
    assert shadow.cash == 100.0
    assert shadow.positions["A"].quantity == 100
    assert executable == set()

    shadow_ok, executable_ok = build_shadow_account(
        account, exited={"A"}, close_prices={"A": 9.0},
        cards={(day, "A"): TradabilityCard()}, day=day,
    )
    assert shadow_ok.cash == 1000.0
    assert "A" not in shadow_ok.positions
    assert executable_ok == {"A"}


def test_builtin_market_regime_exit_emits_all_held_and_halt(registry):
    from gateway.panel import Panel
    from portfolio.context import PanelView

    ctx = _ctx(("A", "B"))
    close = np.full((20, 1), 10.0)
    close[-1, 0] = 9.0
    panel = Panel(
        dates=tuple(date(2023, 1, i + 1) for i in range(20)), symbols=("BM.SS",),
        data={"close": close}, provisional=np.zeros((20, 1), dtype=bool),
    )
    ctx.panel = PanelView(panel, 19)
    gate = registry.require("market_regime_exit@1", slot="portfolio_risk").factory({
        "benchmark": "BM.SS", "ma": 20, "halt_new": True,
    })
    decision = gate.evaluate_exits(ctx)
    assert [i.symbol for i in decision.exits] == ["A", "B"]
    assert decision.halt_new is True


def test_live_rejects_stateful_portfolio_gate_without_nav_state(test_db, registry):
    from portfolio import library
    from portfolio.live import generate_daily_list
    from portfolio.strategy import parse_strategy_config

    data = _config(registry, "2023-01-06").to_dict()
    data["portfolio_risk"] = [{"module": "drawdown_throttle@1", "params": {}}]
    cfg = parse_strategy_config(data, registry)
    library.ensure_strategy(test_db, "stateful-live")
    version = library.add_version(test_db, "stateful-live", cfg)
    with pytest.raises(RuntimeError, match="state unavailable"):
        generate_daily_list(
            test_db, strategy_version_id=version["id"], user_id=1,
            as_of=__import__("datetime").datetime(2023, 1, 10, 14), registry=registry,
        )


@pytest.mark.integration
def test_blocked_backtest_day_preserves_cash_position_and_pending(test_db, registry):
    from portfolio.backtester import run_backtest
    from engine.store import EngineStore

    days = _write_market(test_db)
    blocked_day = days[5].date()
    result = run_backtest(
        test_db, config=_config(registry, blocked_day.isoformat()), registry=registry,
        start=days[0].date(), end=blocked_day, store=True,
    )
    control_cfg = _config(registry, "2099-01-01")
    control = run_backtest(
        test_db, config=control_cfg, registry=registry,
        start=days[0].date(), end=blocked_day, store=False,
    )
    assert result["daily_nav"][-1]["cash"] == control["daily_nav"][-1]["cash"]
    held = EngineStore.load_positions(test_db, result["run_id"], blocked_day.isoformat())
    assert {row["symbol"] for row in held} == {"AAA.SS", "BBB.SS"}
    assert {row["symbol"] for row in result["pending_exits"]} == {"AAA.SS", "BBB.SS"}
    assert all(row["source"] == "portfolio" for row in result["pending_exits"])
    assert all(row["decision_date"] == blocked_day.isoformat() for row in result["pending_exits"])
