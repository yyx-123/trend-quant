"""P0-B：递归 signal 条件树、三值逻辑与准备钩子。"""

from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace

import numpy as np
import pytest

from gateway.panel import Panel
from portfolio.context import PanelView
from portfolio.registry import ModuleSpec, fresh_registry
from portfolio.slots import register_builtin_modules
from portfolio.slots.signal import SignalEvent
from portfolio.slots.universe import UniverseMember
from portfolio.strategy import StrategyConfigError, parse_strategy_config

pytestmark = pytest.mark.unit


class ProbeSignal:
    def __init__(self, params):
        self.label = params.get("label", "probe")
        self.enabled = bool(params.get("enabled", False))
        self.unknown = bool(params.get("unknown", False))
        self.event_kind = params.get("event_kind", "entry")
        self.prepare_calls = 0
        self.gateway_calls = 0
        self.scan_calls = 0

    def prepare(self, panel):
        self.prepare_calls += 1

    def prepare_with_gateway(self, gateway, symbols, since):
        self.gateway_calls += 1

    def condition_valid(self, ctx, symbol, kind):
        return "forced_unknown" if self.unknown else None

    def scan(self, ctx, members):
        self.scan_calls += 1
        if not self.enabled:
            return []
        return [
            SignalEvent(m.symbol, self.event_kind, ctx.date, {"label": self.label})
            for m in members
        ]


@pytest.fixture
def registry():
    reg = fresh_registry()
    register_builtin_modules(reg)
    reg.register(ModuleSpec(
        slot="signal", name="probe", version=1, factory=ProbeSignal,
        params_schema={
            "label": {"type": "string", "default": "probe"},
            "enabled": {"type": "boolean", "default": False},
            "unknown": {"type": "boolean", "default": False},
            "event_kind": {"type": "string", "default": "entry", "choices": ["entry", "exit"]},
        },
    ))
    return reg


def leaf(label, *, enabled=False, unknown=False, kind="entry"):
    return {
        "module": "probe@1", "scope": "symbol",
        "params": {"label": label, "enabled": enabled, "unknown": unknown, "event_kind": kind},
    }


def node(op, *children):
    return {"op": op, "children": list(children)}


def make_tree(registry, entry_tree, exit_tree=None):
    from portfolio.condition_tree import ConditionTreeSignal

    return ConditionTreeSignal(
        {"entry_tree": entry_tree, "exit_tree": exit_tree}, registry
    )


def ctx_and_members():
    panel = Panel(
        dates=(date(2023, 1, 2),), symbols=("M00.SS",),
        data={"close": np.ones((1, 1)), "amount": np.ones((1, 1)) * 1e8},
        provisional=np.zeros((1, 1), dtype=bool),
    )
    day = panel.dates[0]
    ctx = SimpleNamespace(
        date=day, as_of=datetime.combine(day, time(15)), panel=PanelView(panel, 0),
        account=SimpleNamespace(positions={}), params={}, run_seed=day.toordinal(),
    )
    return ctx, [UniverseMember("M00.SS")]


@pytest.mark.parametrize(
    "states,expected",
    [
        ({"A", "B"}, True),
        ({"C", "D"}, True),
        ({"A", "C"}, False),
        ({"A", "B", "C", "D"}, True),
    ],
)
def test_or_of_and_truth_table_and_deduplication(registry, states, expected):
    tree = make_tree(registry, node(
        "or",
        node("and", leaf("A", enabled="A" in states), leaf("B", enabled="B" in states)),
        node("and", leaf("C", enabled="C" in states), leaf("D", enabled="D" in states)),
    ))
    ctx, members = ctx_and_members()
    events = tree.scan(ctx, members)
    assert bool(events) is expected
    assert len(events) <= 1
    if len(states) == 4:
        assert len(events[0].meta["condition_tree"]["true_branches"]) == 2


@pytest.mark.parametrize(
    "states,expected",
    [
        ({"A", "B"}, True),
        ({"A", "C", "D"}, True),
        ({"A", "C"}, False),
        ({"B", "C", "D"}, False),
        ({"A", "B", "C", "D"}, True),
    ],
)
def test_three_level_and_or_tree(registry, states, expected):
    tree = make_tree(registry, node(
        "and", leaf("A", enabled="A" in states),
        node("or", leaf("B", enabled="B" in states),
             node("and", leaf("C", enabled="C" in states), leaf("D", enabled="D" in states))),
    ))
    ctx, members = ctx_and_members()
    assert bool(tree.scan(ctx, members)) is expected


def test_entry_and_exit_trees_are_independent(registry):
    tree = make_tree(
        registry,
        node("and", leaf("entry-a", enabled=True), leaf("entry-b", enabled=True)),
        node("or", leaf("exit-a", kind="exit"), leaf("exit-b", enabled=True, kind="exit")),
    )
    ctx, members = ctx_and_members()
    events = tree.scan(ctx, members)
    assert [(e.symbol, e.kind) for e in events] == [("M00.SS", "entry"), ("M00.SS", "exit")]


def test_unknown_uses_three_value_logic_not_boolean_false(registry):
    from portfolio.condition_tree import evaluate_tree

    ctx, members = ctx_and_members()
    unknown_or_false = make_tree(
        registry, node("or", leaf("U", unknown=True), leaf("F"))
    )
    unknown_or_false.scan(ctx, members)
    result = evaluate_tree(unknown_or_false.entry_tree, ctx, "M00.SS", "entry")
    assert result.valid is False
    assert "forced_unknown" in result.meta["reason"]

    true_or_unknown = make_tree(
        registry, node("or", leaf("T", enabled=True), leaf("U", unknown=True))
    )
    true_or_unknown.scan(ctx, members)
    assert evaluate_tree(true_or_unknown.entry_tree, ctx, "M00.SS", "entry").kind == "entry"

    false_and_unknown = make_tree(
        registry, node("and", leaf("F"), leaf("U", unknown=True))
    )
    false_and_unknown.scan(ctx, members)
    known_false = evaluate_tree(false_and_unknown.entry_tree, ctx, "M00.SS", "entry")
    assert known_false.valid is True and known_false.kind == "none"


def test_prepare_and_stateful_scan_reach_every_leaf_without_short_circuit(registry):
    tree = make_tree(registry, node(
        "or", leaf("first", enabled=True), leaf("second", enabled=True),
        node("and", leaf("third", enabled=True), leaf("fourth", enabled=True)),
    ))
    ctx, members = ctx_and_members()
    tree.prepare(ctx.panel)
    tree.prepare_with_gateway(object(), ["M00.SS"], date(2022, 1, 1))
    tree.scan(ctx, members)
    assert [item.instance.prepare_calls for item in tree.leaves] == [1, 1, 1, 1]
    assert [item.instance.gateway_calls for item in tree.leaves] == [1, 1, 1, 1]
    assert [item.instance.scan_calls for item in tree.leaves] == [1, 1, 1, 1]


@pytest.mark.parametrize(
    "bad_tree",
    [
        {"op": "not", "children": [{"module": "probe@1", "scope": "symbol", "params": {}}]},
        {"op": "and", "children": []},
        {"module": "by_freshness@1", "scope": "symbol", "params": {}},
        {"module": "probe@1", "params": {}},
        {"module": "probe@1", "scope": "portfolio", "params": {}},
    ],
)
def test_invalid_trees_rejected_at_strategy_load(registry, bad_tree):
    with pytest.raises(StrategyConfigError):
        parse_strategy_config({
            "name": "bad-tree",
            "signal": {"module": "condition_tree@1", "params": {
                "entry_tree": bad_tree, "exit_tree": leaf("ok"),
            }},
        }, registry)


def test_cycle_and_node_limit_rejected(registry):
    cyclic = {"op": "and", "children": []}
    cyclic["children"].append(cyclic)
    with pytest.raises(StrategyConfigError, match="cycle|depth"):
        parse_strategy_config({
            "name": "cycle",
            "signal": {"module": "condition_tree@1", "params": {"entry_tree": cyclic}},
        }, registry)
    too_large = node("or", *[leaf(f"L{i}") for i in range(65)])
    with pytest.raises(StrategyConfigError, match="node"):
        parse_strategy_config({
            "name": "too-large",
            "signal": {"module": "condition_tree@1", "params": {"entry_tree": too_large}},
        }, registry)


def test_legacy_any_all_hash_and_behavior_unchanged(registry):
    cfg = parse_strategy_config({
        "name": "legacy-meta",
        "signal": {"module": "any_of@1", "params": {"members": [
            {"module": "always_entry@1", "params": {}},
            {"module": "ma_cross@1", "params": {"n": 20}},
        ]}},
    }, registry)
    assert cfg.config_hash() == "93486e7750e9bca87c9dd06fcc4e2b950e37a7f4fb2fde30261a7e980e7679bd"


def test_real_tree_passes_future_tamper_module_gate(registry):
    from portfolio.condition_tree import ConditionTreeSignal
    from research.module_gate import run_module_gate

    params = {
        "entry_tree": node("and",
            {"module": "ma_cross@1", "scope": "symbol", "params": {"n": 20}},
            {"module": "channel_breakout@1", "scope": "symbol", "params": {}},
        ),
        "exit_tree": {"module": "ma_cross@1", "scope": "symbol", "params": {"n": 20}},
    }
    report = run_module_gate(lambda p: ConditionTreeSignal(p, registry), slot="signal", params=params)
    assert report["passed"], report


@pytest.mark.integration
def test_backtest_and_live_use_same_condition_tree_scan_path(test_db, registry):
    import pandas as pd

    from portfolio import library
    from portfolio.backtester import run_backtest
    from portfolio.live import generate_daily_list

    days = pd.bdate_range("2023-01-02", periods=40)
    close = np.full(len(days), 10.0)
    frame = pd.DataFrame({
        "time": days, "open": close, "high": close, "low": close, "close": close,
        "volume": np.full(len(days), 1e6), "amount": np.full(len(days), 1e7),
    })
    for mode in ("qfq", "raw"):
        test_db.save_market_data("M00.SS", frame, price_mode=mode)
    test_db.save_instrument_metadata([{
        "symbol": "M00.SS", "name": "M00", "enabled": 1, "asset_type": "etf",
    }])
    cfg = parse_strategy_config({
        "name": "tree-parity",
        "universe": {"module": "static_list@1", "params": {"symbols": ["M00.SS"]}},
        "signal": {"module": "condition_tree@1", "params": {
            "entry_tree": node("and", leaf("entry-a", enabled=True), leaf("entry-b", enabled=True)),
            "exit_tree": leaf("exit", kind="exit"),
        }},
        "rank": {"module": "by_freshness@1", "params": {}},
        "sizing": {"module": "fixed_slots@1", "params": {"slots": 1}},
        "portfolio_risk": [],
        "position_risk": {"module": "none@1", "params": {}},
        "execution": {"module": "tail_session@1", "params": {
            "slippage_base": 0.0, "slippage_tail": 0.0,
        }},
    }, registry)
    day = days[-1].date()
    result = run_backtest(
        test_db, config=cfg, registry=registry, start=day, end=day, store=False,
    )
    assert [t["symbol"] for t in result["trades"] if t["side"] == "buy"] == ["M00.SS"]

    library.ensure_strategy(test_db, "tree-parity")
    version = library.add_version(test_db, "tree-parity", cfg)
    target = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=1,
        as_of=datetime.combine(day, time(14)), registry=registry,
    )
    assert [item["symbol"] for item in target["buys"]] == ["M00.SS"]
