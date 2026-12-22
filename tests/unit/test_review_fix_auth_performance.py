"""Regression tests for authorization, performance and runtime review fixes.

All databases are temporary. Controlled research runners never dispatch a real
experiment, open a production database, or touch the holdout window.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from gateway.panel import Panel
from portfolio import library
import portfolio.reports  # Load real metric aliases before controlled monkeypatches.
from portfolio.backtester import run_backtest
from portfolio.context import PanelView
from portfolio.live import _live_universe_symbols, generate_daily_list
from portfolio.registry import ModuleSpec, fresh_registry
from portfolio.slots import register_builtin_modules
from portfolio.slots.execution import AllOfSignal
from portfolio.slots.signal import SignalEvent
from portfolio.strategy import parse_strategy_config
from research import experiments, lifecycle, plans, sessions, topics, verdict
from research.errors import IntakeRejected
from research.preflight import validate_universe_binding

pytestmark = pytest.mark.unit


@pytest.fixture
def registry():
    reg = fresh_registry()
    register_builtin_modules(reg)
    return reg


def _binding(module, params):
    return {"module": module, "params": params}


def _strategy_dict(*, name="review-fix", universe=None, signal=None, slots=2):
    return {
        "name": name,
        "universe": universe or _binding("static_list@1", {"symbols": ["AAA.SS"]}),
        "signal": signal or _binding("always_entry@1", {}),
        "rank": _binding("by_freshness@1", {}),
        "sizing": _binding("fixed_slots@1", {"slots": slots}),
        "portfolio_risk": [],
        "position_risk": _binding("none@1", {}),
        "execution": _binding("tail_session@1", {"slippage_base": 0.0, "slippage_tail": 0.0}),
    }


def _creation_spec(module, universe_params, *, slots=2):
    strategy = _strategy_dict(
        name="protocol-frozen-fixture", universe=_binding(module, universe_params), slots=slots,
    )
    diff = []
    for slot in ("universe", "signal", "rank", "sizing", "portfolio_risk", "position_risk", "execution"):
        binding = strategy[slot]
        if slot == "portfolio_risk":
            diff.append({"slot": slot, "to": []})
        else:
            diff.append({"slot": slot, "to": binding["module"], "params": binding["params"]})
    return {"base": "blank-base@1", "diff": diff, "window": ["2023-01-02", "2023-12-29"]}


def _write_flat_symbol(db, symbol, days, *, enabled=1, category_l2="银行"):
    closes = np.full(len(days), 10.0)
    frame = pd.DataFrame({
        "time": days, "open": closes, "high": closes, "low": closes, "close": closes,
        "volume": np.full(len(days), 1_000_000), "amount": np.full(len(days), 10_000_000),
    })
    db.save_market_data(symbol, frame, price_mode="qfq")
    db.save_market_data(symbol, frame, price_mode="raw")
    db.save_instrument_metadata([{
        "symbol": symbol, "name": symbol, "enabled": enabled, "asset_type": "etf",
        "category_l1": "ETF", "category_l2": category_l2, "category_l3": "",
    }])


def _broad_context(metadata):
    days = tuple(pd.bdate_range("2023-01-02", periods=20).date)
    symbols = tuple(sorted(metadata))
    panel = Panel(
        dates=days, symbols=symbols,
        data={"close": np.full((20, len(symbols)), 10.0),
              "amount": np.full((20, len(symbols)), 200_000_000.0)},
        provisional=np.zeros((20, len(symbols)), dtype=bool),
    )
    service = SimpleNamespace(instruments=lambda wanted=None: (
        metadata if wanted is None else {s: metadata[s] for s in wanted if s in metadata}
    ))
    return SimpleNamespace(
        gateway=SimpleNamespace(metadata=service), panel=PanelView(panel, 19),
        date=days[-1], as_of=datetime.combine(days[-1], time(15)),
    )


def _composite(registry, module, params):
    config = parse_strategy_config({
        "name": "composite-authorization-fixture", "universe": _binding(module, params),
    }, registry)
    binding = config.slots["universe"]
    return registry.require(binding.module, slot="universe").factory(binding.params)


def test_broad_universe_ignores_label_changes_but_user_explicit_filter_bites(registry):
    symbols = ("AAA.SS", "BBB.SS", "CCC.SS")
    metadata = {
        symbol: {"symbol": symbol, "enabled": 1, "asset_type": "all",
                 "category_l1": "ETF", "category_l2": label, "category_l3": ""}
        for symbol, label in zip(symbols, ("银行", "证券", "银行"))
    }
    leaves = [
        {"module": "category_filter@1", "params": {"asset_type": "all"}},
        {"module": "liquidity_filter@1", "params": {"min_amount20": 100_000_000}},
    ]
    before = _composite(registry, "all_of@1", {"members": leaves}).members(_broad_context(metadata))
    assert [m.symbol for m in before] == list(symbols)
    for symbol, label in zip(symbols, ("证券", "银行", "证券")):
        metadata[symbol]["category_l2"] = label
    after = _composite(registry, "all_of@1", {"members": leaves}).members(_broad_context(metadata))
    assert [m.symbol for m in after] == [m.symbol for m in before]
    assert [m.category_l2 for m in after] == ["证券", "银行", "证券"]

    explicit = {
        "members": [
            {"module": "category_filter@1", "params": {
                "asset_type": "all", "levels": {"category_l2": ["银行"]}}},
            {"module": "liquidity_filter@1", "params": {"min_amount20": 100_000_000}},
        ],
        "provenance": "user_explicit", "reason": "用户明确只研究当前银行行业标签",
    }
    validate_universe_binding("all_of@2", explicit)
    filtered = _composite(registry, "all_of@2", explicit).members(_broad_context(metadata))
    assert [(m.symbol, m.category_l2) for m in filtered] == [("BBB.SS", "银行")]


def _protocol_case(db, registry, specs):
    from portfolio.seed import seed_default_library

    seed_default_library(db, registry)
    session = sessions.register_session(db, "ai", label="review-protocol", channel="test")
    topic = topics.create_topic(
        db, session_id=session["session_id"], title="冻结池授权",
        question="protocol_frozen 是否只能绑定当前精确计划格？",
    )
    charter = plans.create_charter(
        db, session_id=session["session_id"], topic_id=topic["id"], claim_scope="bounded",
        objective={"primary": "验证冻结行业池的真实入口授权"},
        axes={"universe": ["frozen-industry"]}, budget={"max_experiments": 10},
        stop_rules={"on_exhausted": "stop_scoped"},
    )
    cells = [{
        "family_key": f"frozen-{index}", "role": "anchor",
        "evaluation_module": "portfolio_backtest@1",
        "hypothesis": f"冻结行业池计划格 {index} 的授权必须精确生效",
        "dimensions": {"universe_provenance": "protocol_frozen",
                       "universe_reason": "charter 冻结的行业研究范围"},
        "planned_spec": spec, "required": True,
        "expected_information": "只接受当前课题、当前协议和完全一致的 spec",
    } for index, spec in enumerate(specs)]
    protocol = plans.create_protocol(
        db, session_id=session["session_id"], charter_id=charter["id"], cells=cells,
    )
    return {"session": session, "topic": topic, "charter": charter, "protocol": protocol}


def _frozen_spec(symbol="AAA.SS", *, slots=2):
    return _creation_spec("all_of@2", {
        "members": [
            {"module": "static_list@1", "params": {"symbols": [symbol]}},
            {"module": "liquidity_filter@1", "params": {"min_amount20": 100_000_000}},
        ],
        "provenance": "protocol_frozen", "reason": "charter 冻结的行业研究范围",
    }, slots=slots)


def _propose_protocol(db, registry, case, *, spec, cell_id, topic_id=None):
    return experiments.propose_experiment(
        db, session_id=case["session"]["session_id"], title="冻结池授权探针",
        topic_id=topic_id or case["topic"]["id"], evaluation_module="portfolio_backtest@1",
        spec=spec, hypothesis="冻结行业池只能通过真实且当前的 protocol cell 下发",
        protocol_cell_id=cell_id, registry=registry,
    )


def test_protocol_frozen_real_intake_accepts_current_cell(test_db, registry):
    spec = _frozen_spec()
    case = _protocol_case(test_db, registry, [spec])
    cell = case["protocol"]["cells"][0]
    accepted = _propose_protocol(test_db, registry, case, spec=spec, cell_id=cell["id"])
    assert accepted["status"] == "queued"
    with test_db.connect() as conn:
        link = conn.execute(
            "SELECT protocol_cell_id FROM research_experiment_protocol_links WHERE experiment_id = ?",
            (accepted["id"],),
        ).fetchone()
    assert link["protocol_cell_id"] == cell["id"]


@pytest.mark.parametrize("mismatch", ["topic", "spec"])
def test_protocol_frozen_real_intake_rejects_wrong_topic_or_spec(test_db, registry, mismatch):
    spec = _frozen_spec()
    case = _protocol_case(test_db, registry, [spec])
    cell_id = case["protocol"]["cells"][0]["id"]
    topic_id = case["topic"]["id"]
    actual_spec = spec
    expected = "spec does not exactly match"
    if mismatch == "topic":
        other = topics.create_topic(
            test_db, session_id=case["session"]["session_id"], title="其他课题",
            question="其他课题能否盗用冻结格？",
        )
        topic_id = other["id"]
        expected = "topic mismatch"
    else:
        actual_spec = _frozen_spec(slots=3)
    with pytest.raises(IntakeRejected, match=expected):
        _propose_protocol(test_db, registry, case, spec=actual_spec, cell_id=cell_id, topic_id=topic_id)


def test_protocol_frozen_real_intake_rejects_superseded_protocol(test_db, registry):
    old_spec = _frozen_spec("AAA.SS")
    new_spec = _frozen_spec("BBB.SS")
    case = _protocol_case(test_db, registry, [old_spec])
    old_cell_id = case["protocol"]["cells"][0]["id"]
    plans.create_protocol(
        test_db, session_id=case["session"]["session_id"], charter_id=case["charter"]["id"],
        cells=[{
            "family_key": "replacement", "role": "anchor",
            "evaluation_module": "portfolio_backtest@1",
            "hypothesis": "替代协议格也必须保持冻结池授权一致",
            "dimensions": {"universe_provenance": "protocol_frozen",
                           "universe_reason": "charter 冻结的行业研究范围"},
            "planned_spec": new_spec, "required": True,
            "expected_information": "替代旧协议并保留审计链",
        }],
        supersedes=case["protocol"]["id"],
    )
    with pytest.raises(IntakeRejected, match="superseded protocol"):
        _propose_protocol(test_db, registry, case, spec=old_spec, cell_id=old_cell_id)


@pytest.mark.integration
def test_daily_list_preloads_and_buys_disabled_symbol_unique_to_second_any_of_leaf(test_db, registry):
    days = pd.bdate_range("2023-01-02", periods=70)
    _write_flat_symbol(test_db, "AAA.SS", days, enabled=1)
    _write_flat_symbol(test_db, "BBB.SS", days, enabled=0)
    config = parse_strategy_config(_strategy_dict(
        name="live-second-leaf-disabled",
        universe=_binding("any_of@1", {"members": [
            {"module": "static_list@1", "params": {"symbols": ["AAA.SS"]}},
            {"module": "static_list@1", "params": {"symbols": ["BBB.SS"]}},
        ]}),
    ), registry)
    assert _live_universe_symbols(test_db, config, set()) == ["AAA.SS", "BBB.SS"]
    library.ensure_strategy(test_db, "live-second-leaf-disabled")
    version = library.add_version(test_db, "live-second-leaf-disabled", config)
    user = test_db.create_user("second-leaf-user", "pass12345")
    target = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=datetime.combine(days[-1].date(), time(14)), registry=registry,
    )
    assert {item["symbol"] for item in target["buys"]} == {"AAA.SS", "BBB.SS"}
    assert set(target["target_holdings"]) == {"AAA.SS", "BBB.SS"}


def _append_real_verdict(db, *, session_id, topic_id, experiment_id, module, spec, evidence):
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_experiments
               (id,title,owner_session,created_by,topic_id,evaluation_module,
                subject_key,spec_json,hypothesis,status,attempt_index)
               VALUES (?,?,?,?,?,?,?,?,?,?,1)""",
            (experiment_id, f"真实 verdict {experiment_id}", session_id, "ai", topic_id,
             module, f"subject-{experiment_id}", json.dumps(spec),
             "用真实 verdict 生命周期固定结论与性能口径", "queued"),
        )
    lifecycle.transition(db, experiment_id, "running")
    lifecycle.transition(db, experiment_id, "evaluating")
    verdict.insert_platform_verdict(
        db, experiment_id=experiment_id, baseline={}, evidence=evidence, warnings=[],
        report={}, suggested_verdict="confirmed",
    )
    return verdict.confirm_verdict(
        db, experiment_id=experiment_id, final_verdict="confirmed",
        reasoning="仅确认临时库中的受控证据，不涉及正式实验或样本外", session_id=session_id,
    )


def _session_and_topic(db, label):
    session = sessions.register_session(db, "ai", label=label, channel="test")
    topic = topics.create_topic(
        db, session_id=session["session_id"], title=label,
        question="真实定论、主表和结论摘要是否使用同一份主口径证据？",
    )
    return session, topic


def test_real_confirmed_verdict_coexists_with_below_potential_and_no_qualified_copy(test_db):
    from research.conclusion import build_conclusion_summary

    session, topic = _session_and_topic(test_db, "confirmed-below-potential")
    evidence = {
        "performance_grade": "below_potential",
        "experiment_summary": {"annual_return": 0.22, "sharpe": 0.92, "max_drawdown": -0.44},
        "position_count_series": [{"date": "2023-01-03", "count": 10}],
    }
    confirmed = _append_real_verdict(
        test_db, session_id=session["session_id"], topic_id=topic["id"],
        experiment_id="E-CONFIRMED-BELOW", module="portfolio_backtest@1",
        spec={"expect": "positive"}, evidence=evidence,
    )
    assert confirmed["final_verdict"] == "confirmed"
    assert confirmed["evidence"]["performance_grade"] == "below_potential"
    summary = build_conclusion_summary(test_db, topic["id"])
    assert summary["verdict_counts"] == {"confirmed": 1}
    assert summary["performance_grades"] == {"below_potential": 1}
    assert summary["found_qualified"] is False and summary["found_excellent"] is False
    assert summary["performance_note"] == "截至现在，未找到合格/优秀的可实盘策略"


def _summary(annual, sharpe, drawdown):
    return {"annual_return": annual, "sharpe": sharpe, "max_drawdown": drawdown,
            "sortino": sharpe, "calmar": 0.0, "turnover": 0.0}


def test_head_to_head_two_leg_grades_are_exact_with_controlled_runner(test_db, registry, monkeypatch):
    from portfolio import service as portfolio_service
    from research.evaluations.head_to_head import run_head_to_head
    import rule_backtest.metrics as metrics_module

    versions = []
    for line in ("h2h-exact-a", "h2h-exact-b"):
        config = parse_strategy_config(_strategy_dict(name=line), registry)
        library.ensure_strategy(test_db, line)
        versions.append(library.add_version(test_db, line, config))
    spec = {"base": versions[0]["id"], "ref": versions[1]["id"],
            "window": ["2023-01-02", "2023-01-03"], "initial_capital": 1_000_000}
    summaries = {"a": _summary(0.25, 1.20, -0.08), "b": _summary(0.22, 0.92, -0.44)}
    ref_profile = {versions[0]["id"]: "a", versions[1]["id"]: "b"}

    def fake_run(db, *, market_db=None, config, registry, run_params, strategy_ref):
        profile = ref_profile[strategy_ref]
        start, end = run_params["window"]
        return {"run_id": f"R-H2H-{profile}", "daily_nav": [
            {"date": start, "equity": 1_000_000, "exposure": 0.5, "profile": profile},
            {"date": end, "equity": 1_010_000, "exposure": 0.5, "profile": profile},
        ]}

    monkeypatch.setattr(portfolio_service, "run_backtest", fake_run)
    monkeypatch.setattr(metrics_module, "compute_summary",
                        lambda nav, trades, turnover_total: dict(summaries[nav[0]["profile"]]))
    monkeypatch.setattr(metrics_module, "is_degenerate_summary", lambda rows, summary: False)
    monkeypatch.setattr(portfolio_service, "load_fills", lambda db, run_id: [])
    monkeypatch.setattr(portfolio_service, "load_positions",
                        lambda db, run_id: [{"date": "2023-01-03", "symbol": "AAA.SS"}])
    result = run_head_to_head(
        test_db, {"id": "E-H2H-EXACT", "spec_json": json.dumps(spec), "attempt_index": 1},
        {"registry": registry, "market_db": test_db},
    )
    assert result["evidence"]["performance_grade_a"] == "excellent"
    assert result["evidence"]["performance_grade_b"] == "below_potential"


@pytest.mark.integration
def test_walk_forward_every_fold_grade_is_exact_with_controlled_runner(test_db, registry, monkeypatch):
    from portfolio import service as portfolio_service
    from portfolio.seed import seed_default_library
    from research.evaluations import backtest as backtest_module
    import rule_backtest.metrics as metrics_module

    seed_default_library(test_db, registry)
    spec = _creation_spec("static_list@1", {"symbols": ["AAA.SS"]})
    spec.update({"window": ["2023-01-02", "2023-06-30"], "window_mode": "walk_forward", "n_folds": 3})
    folds = backtest_module._wf_fold_windows(*spec["window"], 3)
    fold_index = {tuple(window): index for index, window in enumerate(folds)}
    exp = [_summary(0.25, 1.20, -0.08), _summary(0.16, 0.85, -0.18), _summary(0.22, 0.92, -0.44)]
    base = [_summary(0.12, 0.65, -0.20) for _ in folds]
    summaries = {**{f"experiment-{i}": s for i, s in enumerate(exp)},
                 **{f"base-{i}": s for i, s in enumerate(base)}, "stitched": _summary(0, 0, 0)}
    nav_by_run = {}

    def fake_run(db, *, market_db=None, config, registry, run_params, strategy_ref):
        index = fold_index[tuple(run_params["window"])]
        kind = "experiment" if str(strategy_ref).startswith("experiment:") else "base"
        profile = f"{kind}-{index}"
        run_id = f"R-WF-{profile}"
        nav = [{"date": str(day.date()), "equity": 1_000_000 + 10_000 * offset,
                "exposure": 0.5, "profile": profile}
               for offset, day in enumerate(pd.bdate_range(run_params["window"][0], periods=3))]
        nav_by_run[run_id] = nav
        return {"run_id": run_id, "daily_nav": nav, "trades": [], "unfilled": []}

    def fake_summary(nav, trades, turnover_total):
        return dict(summaries[nav[0].get("profile", "stitched") if nav else "stitched"])

    monkeypatch.setattr(portfolio_service, "run_backtest", fake_run)
    monkeypatch.setattr(portfolio_service, "load_positions",
                        lambda db, run_id: [{"date": nav_by_run[run_id][-1]["date"], "symbol": "AAA.SS"}])
    monkeypatch.setattr(metrics_module, "compute_summary", fake_summary)
    monkeypatch.setattr(metrics_module, "is_degenerate_summary", lambda rows, summary: False)
    result = backtest_module.run_portfolio_backtest(
        test_db, {"id": "E-WF-EXACT", "spec_json": json.dumps(spec), "attempt_index": 1},
        {"registry": registry, "market_db": test_db},
    )
    folds_out = result["evidence"]["walk_forward"]["folds"]
    assert [f["performance_grade"] for f in folds_out] == ["excellent", "qualified", "below_potential"]
    assert [f["base_performance_grade"] for f in folds_out] == ["potential"] * 3
    assert result["evidence"]["performance_grade"] == "not_applicable"
    assert result["evidence"]["performance_grade_scope"] == "folds_only"


def test_event_and_bucket_primary_20_reach_main_table_and_conclusion(test_db, monkeypatch):
    from research.conclusion import build_conclusion_summary

    session, topic = _session_and_topic(test_db, "primary-20-report")
    event_evidence = {"performance_grade": "not_applicable", "primary_horizon": 20,
                      "per_horizon": {"5": {"delta_mean": 0.05, "t_stat": 0.5},
                                      "20": {"delta_mean": 0.20, "t_stat": 2.0}}}
    bucket_evidence = {"performance_grade": "not_applicable", "primary_horizon": 20,
                       "q_spread": 0.30, "bucket_table": [{"bucket": 1}, {"bucket": 5}]}
    event = _append_real_verdict(
        test_db, session_id=session["session_id"], topic_id=topic["id"],
        experiment_id="E-EVENT-PRIMARY20", module="event_study@1",
        spec={"expect": "positive", "horizons": [5, 20], "primary_horizon": 20}, evidence=event_evidence,
    )
    bucket = _append_real_verdict(
        test_db, session_id=session["session_id"], topic_id=topic["id"],
        experiment_id="E-BUCKET-PRIMARY20", module="bucket_analysis@1",
        spec={"expect": "positive", "horizons": [5, 20], "primary_horizon": 20}, evidence=bucket_evidence,
    )
    rows = [
        {"id": "E-EVENT-PRIMARY20", "evaluation_module": "event_study@1",
         "status": "verdicted", "verdict": event["final_verdict"], "evidence": event["evidence"]},
        {"id": "E-BUCKET-PRIMARY20", "evaluation_module": "bucket_analysis@1",
         "status": "verdicted", "verdict": bucket["final_verdict"], "evidence": bucket["evidence"]},
    ]
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts" / "research_report"))
    from render_report import metric_row

    main_rows = [metric_row(row) for row in rows]
    assert [row[6] for row in main_rows] == ["0.2", "0.3"]
    assert main_rows[0][7] == "2"
    conclusion = build_conclusion_summary(test_db, topic["id"])
    assert conclusion["effect_sizes"]["by_module"] == {
        "event_study": {"n": 1, "median": pytest.approx(0.20)},
        "bucket_analysis": {"n": 1, "median": pytest.approx(0.30)},
    }
    assert conclusion["effect_sizes"]["median"] == pytest.approx(0.25)


def test_legacy_all_of_exit_scan_golden(registry):
    class Leg:
        def __init__(self, exits):
            self.exits = set(exits)

        def scan(self, ctx, members):
            return [SignalEvent(symbol=s, kind="exit", date=ctx.date, meta={"leg": True})
                    for s in sorted(self.exits)]

    combo = AllOfSignal({"members": [{"module": "macd_cross@1"}]}, registry)
    ctx = SimpleNamespace(date=date(2024, 3, 15))
    combo._subs = [(Leg({"AAA.SS"}), "leg-a"), (Leg({"BBB.SS"}), "leg-b")]
    assert combo.scan(ctx, []) == []
    combo._subs = [(Leg({"AAA.SS"}), "leg-a"), (Leg({"AAA.SS"}), "leg-b")]
    golden = [(e.symbol, e.kind, e.date, e.meta) for e in combo.scan(ctx, [])]
    assert golden == [("AAA.SS", "exit", date(2024, 3, 15), {"all_of": True})]


class _UnknownEntrySignal:
    def __init__(self, params):
        self.params = params

    def condition_valid(self, ctx, symbol, kind):
        return "forced_unknown_for_full_backtest"

    def scan(self, ctx, members):
        return [SignalEvent(symbol=m.symbol, kind="entry", date=ctx.date,
                            meta={"reason": "must_not_enter_while_unknown"}) for m in members]


@pytest.mark.integration
def test_condition_tree_unknown_full_backtest_does_not_enter(test_db, registry):
    registry.register(ModuleSpec(
        slot="signal", name="review_unknown", version=1, factory=_UnknownEntrySignal, params_schema={},
    ))
    days = pd.bdate_range("2023-01-02", periods=45)
    _write_flat_symbol(test_db, "AAA.SS", days)
    config = parse_strategy_config(_strategy_dict(
        name="condition-tree-unknown-no-entry",
        signal=_binding("condition_tree@1", {"entry_tree": {
            "module": "review_unknown@1", "scope": "symbol", "params": {},}}),
        slots=1,
    ), registry)
    result = run_backtest(
        test_db, config=config, registry=registry, start=days[-5].date(), end=days[-1].date(), store=False,
    )
    assert result["trades"] == []
    assert result["unfilled"] == []
