"""P0-A：universe 扁平组合、预载超集与自定义授权。"""

from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace

import numpy as np
import pytest

from gateway.panel import Panel
from portfolio.context import PanelView
from portfolio.registry import fresh_registry
from portfolio.slots import register_builtin_modules
from portfolio.strategy import StrategyConfigError, parse_strategy_config

pytestmark = pytest.mark.unit


@pytest.fixture
def registry():
    reg = fresh_registry()
    register_builtin_modules(reg)
    return reg


def _config(module="any_of@1", params=None):
    return {
        "name": "composite-test",
        "universe": {
            "module": module,
            "params": params if params is not None else {
                "members": [
                    {"module": "static_list@1", "params": {"symbols": ["AAA.SS", "BBB.SS"]}},
                    {"module": "static_list@1", "params": {"symbols": ["BBB.SS", "CCC.SS"]}},
                ]
            },
        },
    }


def _ctx():
    symbols = ("AAA.SS", "BBB.SS", "CCC.SS")
    panel = Panel(
        dates=(date(2023, 1, 2),),
        symbols=symbols,
        data={
            "close": np.ones((1, 3)),
            "amount": np.ones((1, 3)) * 1e8,
        },
        provisional=np.zeros((1, 3), dtype=bool),
    )
    meta = {
        s: {
            "symbol": s,
            "enabled": 1,
            "asset_type": "stock",
            "category_l1": "股票",
            "category_l2": f"行业-{s[:1]}",
            "category_l3": "",
        }
        for s in symbols
    }
    metadata = SimpleNamespace(instruments=lambda wanted=None: (
        meta if wanted is None else {s: meta[s] for s in wanted if s in meta}
    ))
    return SimpleNamespace(
        gateway=SimpleNamespace(metadata=metadata),
        panel=PanelView(panel, 0),
        date=panel.dates[0],
        as_of=datetime.combine(panel.dates[0], time(15)),
    )


def test_composite_all_and_any_are_sorted_deduplicated_with_metadata(registry):
    ctx = _ctx()
    any_cfg = parse_strategy_config(_config(), registry)
    all_cfg = parse_strategy_config(_config("all_of@1"), registry)
    any_mod = registry.require("any_of@1", slot="universe").factory(any_cfg.slots["universe"].params)
    all_mod = registry.require("all_of@1", slot="universe").factory(all_cfg.slots["universe"].params)

    assert [m.symbol for m in any_mod.members(ctx)] == ["AAA.SS", "BBB.SS", "CCC.SS"]
    assert [m.symbol for m in all_mod.members(ctx)] == ["BBB.SS"]
    assert all(m.category_l2 for m in any_mod.members(ctx))


@pytest.mark.parametrize(
    "params",
    [
        {"members": []},
        {"members": [{"module": "any_of@1", "params": {"members": []}}]},
        {"members": [{"module": "ghost@1", "params": {}}]},
        {"members": [{"module": "macd_cross@1", "params": {}}]},
    ],
)
def test_composite_rejects_empty_nested_unknown_and_wrong_slot(registry, params):
    with pytest.raises(StrategyConfigError):
        parse_strategy_config(_config(params=params), registry)


def test_custom_composite_v2_provenance_is_hashed(registry):
    base_params = {
        "members": [
            {"module": "category_filter@1", "params": {"levels": {"category_l2": ["银行"]}}},
            {"module": "liquidity_filter@1", "params": {"top_n": 20}},
        ],
        "provenance": "user_explicit",
        "reason": "用户明确选择银行行业与成交额前二十",
    }
    cfg = parse_strategy_config(_config("all_of@2", base_params), registry)
    assert cfg.slots["universe"].params["provenance"] == "user_explicit"
    changed = parse_strategy_config(
        _config("all_of@2", {**base_params, "reason": "另一个明确理由"}), registry
    )
    assert changed.config_hash() != cfg.config_hash()


def test_window_symbol_resolution_uses_union_of_all_leaves(registry):
    from portfolio.backtester import resolve_universe_symbols_for_window

    cfg = parse_strategy_config(_config(), registry)
    metadata = SimpleNamespace(enabled_symbols=lambda asset_type="all": ["AAA.SS"])
    assert resolve_universe_symbols_for_window(metadata, cfg, registry) == [
        "AAA.SS", "BBB.SS", "CCC.SS",
    ]


def test_research_authorization_rejects_implicit_custom_filters():
    from research.errors import ResearchError
    from research.preflight import validate_universe_binding

    custom_members = [
        {"module": "static_list@1", "params": {"symbols": ["AAA.SS"]}},
        {"module": "category_filter@1", "params": {"levels": {"category_l2": ["银行"]}}},
    ]
    with pytest.raises(ResearchError, match="provenance|reason"):
        validate_universe_binding("any_of@1", {"members": custom_members})
    with pytest.raises(ResearchError, match="reason"):
        validate_universe_binding(
            "all_of@2", {"members": custom_members, "provenance": "user_explicit"}
        )

    validate_universe_binding(
        "all_of@2",
        {"members": custom_members,
         "provenance": "user_explicit", "reason": "用户明确指定范围"},
    )
    with pytest.raises(ResearchError, match="protocol"):
        validate_universe_binding(
            "all_of@2",
            {"members": custom_members, "provenance": "protocol_frozen", "reason": "冻结对照"},
        )
    validate_universe_binding(
        "all_of@2",
        {"members": custom_members, "provenance": "protocol_frozen", "reason": "冻结对照"},
        protocol_cell={"id": "PC0001", "protocol_id": "BP0001"},
    )


def test_broad_system_composite_does_not_require_user_authorization():
    from research.preflight import validate_universe_binding

    validate_universe_binding(
        "all_of@1",
        {"members": [
            {"module": "category_filter@1", "params": {"asset_type": "all"}},
            {"module": "liquidity_filter@1", "params": {"min_amount20": 100000000}},
        ]},
    )


def _research_spec(module: str, universe_params: dict) -> dict:
    return {
        "base": "blank-base@1",
        "diff": [
            {"slot": "universe", "to": module, "params": universe_params},
            {"slot": "signal", "to": "always_entry@1", "params": {}},
            {"slot": "rank", "to": "by_freshness@1", "params": {}},
            {"slot": "sizing", "to": "fixed_slots@1", "params": {"slots": 2}},
            {"slot": "portfolio_risk", "to": []},
            {"slot": "position_risk", "to": "none@1", "params": {}},
            {"slot": "execution", "to": "tail_session@1", "params": {}},
        ],
        "window": ["2023-01-01", "2023-12-31"],
    }


def test_research_service_rejects_unauthorized_narrowing(test_db, registry):
    from portfolio.seed import seed_default_library
    from research import experiments, sessions, topics
    from research.errors import IntakeRejected

    seed_default_library(test_db, registry)
    session = sessions.register_session(test_db, "ai", label="p0a", channel="test")
    topic = topics.create_topic(
        test_db, session_id=session["session_id"], title="P0-A 授权",
        question="自定义标的池是否必须留下明确授权来源？",
    )
    members = [{"module": "static_list@1", "params": {"symbols": ["AAA.SS"]}}]
    kwargs = dict(
        session_id=session["session_id"], title="授权探针", topic_id=topic["id"],
        evaluation_module="portfolio_backtest@1",
        hypothesis="明确授权的自定义范围才能在研究入口创建",
        registry=registry,
    )
    with pytest.raises(IntakeRejected, match="provenance"):
        experiments.propose_experiment(
            test_db, **kwargs, spec=_research_spec("any_of@1", {"members": members})
        )
    accepted = experiments.propose_experiment(
        test_db, **kwargs,
        spec=_research_spec("any_of@2", {
            "members": members, "provenance": "user_explicit",
            "reason": "用户明确指定 AAA.SS 作为专项范围",
        }),
    )
    assert accepted["status"] == "queued"


@pytest.mark.integration
def test_any_of_second_leaf_disabled_symbol_is_preloaded_and_traded(test_db, registry):
    import pandas as pd

    from portfolio.backtester import run_backtest

    days = pd.bdate_range("2023-01-02", periods=70)
    for symbol, enabled in (("AAA.SS", 1), ("BBB.SS", 0)):
        closes = np.full(len(days), 10.0)
        frame = pd.DataFrame({
            "time": days, "open": closes, "high": closes,
            "low": closes, "close": closes,
            "volume": np.full(len(days), 1e6),
            "amount": np.full(len(days), 1e7),
        })
        test_db.save_market_data(symbol, frame, price_mode="qfq")
        test_db.save_market_data(symbol, frame, price_mode="raw")
        test_db.save_instrument_metadata([{
            "symbol": symbol, "name": symbol, "enabled": enabled,
            "asset_type": "etf", "category_l1": "ETF",
        }])
    cfg = parse_strategy_config({
        "name": "preload-union",
        "universe": {"module": "any_of@1", "params": {"members": [
            {"module": "static_list@1", "params": {"symbols": ["AAA.SS"]}},
            {"module": "static_list@1", "params": {"symbols": ["BBB.SS"]}},
        ]}},
        "signal": {"module": "always_entry@1", "params": {}},
        "rank": {"module": "by_freshness@1", "params": {}},
        "sizing": {"module": "fixed_slots@1", "params": {"slots": 2}},
        "portfolio_risk": [],
        "position_risk": {"module": "none@1", "params": {}},
        "execution": {"module": "tail_session@1", "params": {
            "slippage_base": 0.0, "slippage_tail": 0.0,
        }},
    }, registry)
    result = run_backtest(
        test_db, config=cfg, registry=registry,
        start=date(2023, 3, 1), end=date(2023, 4, 7), store=False,
    )
    buys = {t["symbol"] for t in result["trades"] if t["side"] == "buy"}
    assert buys == {"AAA.SS", "BBB.SS"}
