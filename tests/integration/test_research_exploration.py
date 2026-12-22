"""探索控制层端到端：计划、实验、覆盖、审查、关题与复现。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from portfolio.library import add_version_yaml, ensure_strategy
from portfolio.registry import ModuleSpec, fresh_registry
from research import lifecycle, sessions, verdict
from research.api import ResearchService
from research.errors import IntakeRejected, ResearchError, TopicError

pytestmark = pytest.mark.integration

STRATEGIES_DIR = Path(__file__).resolve().parents[2] / "src" / "portfolio" / "strategies"


@pytest.fixture
def registry():
    reg = fresh_registry()
    for slot in ("universe", "signal", "rank", "sizing", "portfolio_risk", "position_risk", "execution"):
        reg.register(ModuleSpec(slot=slot, name=f"dummy_{slot}", version=1, factory=lambda p: p))
    return reg


@pytest.fixture
def env(test_db, registry, tmp_path):
    ensure_strategy(test_db, "base-v1", name="基准")
    cfg = """name: base-v1
description: x
universe: {module: dummy_universe@1}
signal: {module: dummy_signal@1}
rank: {module: dummy_rank@1}
sizing: {module: dummy_sizing@1}
portfolio_risk: []
position_risk: {module: dummy_position_risk@1}
execution: {module: dummy_execution@1}
"""
    version = add_version_yaml(test_db, "base-v1", cfg, registry, created_by="human")
    session = sessions.register_session(test_db, "ai", label="exploration-e2e")
    service = ResearchService(test_db, registry=registry, topics_dir=tmp_path / "topics")
    topic = service.propose_topic(
        session_id=session["session_id"], title="控制回撤", question="止损是否只在特定语境降低回撤？"
    )
    return {"db": test_db, "service": service, "session": session, "topic": topic, "base": version["id"]}


def _spec(base_ref, end="2023-12-31"):
    return {
        "base": base_ref,
        "diff": [{
            "slot": "position_risk", "from": "dummy_position_risk@1",
            "to": "dummy_position_risk@1", "params": {},
        }],
        "window": ["2022-01-01", end],
    }


def _cell(spec, hypothesis, *, required=True, atr_role="anchor"):
    return {
        "family_key": "position_stop", "role": atr_role,
        "evaluation_module": "portfolio_backtest@1", "hypothesis": hypothesis,
        "dimensions": {"universe": "unresolved_base", "window": spec["window"]},
        "planned_spec": spec, "required": required,
        "expected_information": "区分局部结果与可外推结论",
    }


def test_full_exploration_lifecycle(env):
    db, service = env["db"], env["service"]
    session, topic = env["session"], env["topic"]
    hypothesis = "沪深300慢退出语境下止损可能降低回撤"
    spec = _spec(env["base"])

    charter = service.create_charter(
        session_id=session["session_id"], topic_id=topic["id"], claim_scope="bounded",
        objective={"primary": "mdd_reduction", "constraints": {"annual_return_cost_pp": 2}},
        axes={"universe": ["unresolved_base", "chinext"], "regime": ["common", "local"]},
        budget={"max_experiments": 1}, stop_rules={"on_exhausted": "stop_scoped"},
    )
    protocol = service.create_protocol(
        session_id=session["session_id"], charter_id=charter["id"],
        cells=[_cell(spec, hypothesis)],
    )
    cell = protocol["cells"][0]
    exp = service.propose_experiment(
        session_id=session["session_id"], title="锚点：慢退出 + 止损",
        topic_id=topic["id"], evaluation_module="portfolio_backtest@1",
        spec=spec, hypothesis=hypothesis, protocol_cell_id=cell["id"], auto_queue=False,
    )
    assert service.get_experiment(exp["id"])["protocol_link"]["protocol_cell_id"] == cell["id"]

    lifecycle.transition(db, exp["id"], "running")
    lifecycle.transition(db, exp["id"], "evaluating")
    verdict.insert_platform_verdict(
        db, experiment_id=exp["id"], baseline={}, evidence={}, warnings=[],
        report={}, suggested_verdict="confirmed",
    )
    verdict.confirm_verdict(
        db, experiment_id=exp["id"], final_verdict="confirmed",
        reasoning="测试：局部证据已落定", session_id=session["session_id"],
    )

    coverage = service.coverage_topic(topic_id=topic["id"])
    assert coverage["summary"]["bounded_coverage_ok"] is True
    assert coverage["summary"]["required_cells"] == {"total": 1, "covered": 1, "skipped": 0, "open": 0}

    pack = service.build_review_input(topic_id=topic["id"], protocol_id=protocol["id"])
    assert pack["charter"]["id"] == charter["id"]
    assert pack["coverage"]["planned_cells"][0]["covered"] is True

    assessment = {
        "covered_cell_ids": [cell["id"]],
        "missing_critical_cell_ids": [],
        "alternative_explanations": ["结果也可能来自市场状态变化"],
        "next_action": {"kind": "stop_scoped"},
        "claim_limit": "仅限当前锚点语境；其他资产未检验",
        "holdout_requested": False,
    }
    recorded = service.record_review(
        session_id=session["session_id"], topic_id=topic["id"], protocol_id=protocol["id"],
        input_experiment_ids=[exp["id"]], reviewer_model="reviewer-test@1",
        skill_git_hash="test-skill-hash", assessment=assessment,
        input_hash=pack["input_hash"],
    )
    assert recorded["next_action"]["kind"] == "stop_scoped"
    assert len(service.list_reviews(topic_id=topic["id"])) == 1

    done = service.conclude_topic(
        topic_id=topic["id"], conclusion="仅在锚点语境内有证据，其他资产未覆盖",
        session_id=session["session_id"], claim_scope="bounded",
    )
    summary = json.loads(done["conclusion_summary_json"])
    assert summary["research_scope"]["claim_scope"] == "bounded"

    folders = list(service.topics_dir.glob(f"{topic['id']}_*"))
    assert len(folders) == 1
    for name in ("TOPIC.md", "PLAN.md", "COVERAGE.md", "REVIEW.md"):
        assert (folders[0] / name).exists(), name

    rerun = service.rerun_experiment(
        experiment_id=exp["id"], session_id=session["session_id"], auto_queue=False,
    )
    assert service.get_experiment(rerun["id"])["protocol_link"]["protocol_cell_id"] == cell["id"]
    after = service.coverage_topic(topic_id=topic["id"])
    assert after["summary"]["n_reproductions"] == 1
    assert after["summary"]["bounded_coverage_ok"] is True


def test_protocol_budget_and_scope_guards(env):
    service, session, topic = env["service"], env["session"], env["topic"]
    spec1, spec2 = _spec(env["base"]), _spec(env["base"], "2024-12-31")
    charter = service.create_charter(
        session_id=session["session_id"], topic_id=topic["id"], claim_scope="bounded",
        objective={"primary": "sharpe"}, axes={"universe": ["unresolved_base"]},
        budget={"max_experiments": 1}, stop_rules={"on_exhausted": "stop_scoped"},
    )
    protocol = service.create_protocol(
        session_id=session["session_id"], charter_id=charter["id"],
        cells=[_cell(spec1, "第一个计划格的锚点假设"), _cell(spec2, "第二个计划格的挑战假设", atr_role="challenge")],
    )
    first = service.propose_experiment(
        session_id=session["session_id"], title="第一格", topic_id=topic["id"],
        evaluation_module="portfolio_backtest@1", spec=spec1, hypothesis="第一个计划格的锚点假设",
        protocol_cell_id=protocol["cells"][0]["id"], auto_queue=False,
    )
    with pytest.raises(IntakeRejected, match="budget"):
        service.propose_experiment(
            session_id=session["session_id"], title="预算外第二格", topic_id=topic["id"],
            evaluation_module="portfolio_backtest@1", spec=spec2, hypothesis="第二个计划格的挑战假设",
            protocol_cell_id=protocol["cells"][1]["id"], auto_queue=False, allow_duplicate=True,
        )
    with pytest.raises(TopicError, match="claim_scope"):
        service.conclude_topic(
            topic_id=topic["id"], conclusion="试验", session_id=session["session_id"]
        )
    lifecycle.transition(service.db, first["id"], "running")

def _confirm(env, exp):
    db, session = env["db"], env["session"]
    lifecycle.transition(db, exp["id"], "running")
    lifecycle.transition(db, exp["id"], "evaluating")
    verdict.insert_platform_verdict(
        db, experiment_id=exp["id"], baseline={}, evidence={}, warnings=[],
        report={}, suggested_verdict="confirmed",
    )
    verdict.confirm_verdict(
        db, experiment_id=exp["id"], final_verdict="confirmed",
        reasoning="测试：计划格证据已落定", session_id=session["session_id"],
    )


def test_planned_topic_rejects_unplanned_and_linked_topic_moves(env):
    service, session, topic = env["service"], env["session"], env["topic"]
    spec = _spec(env["base"])
    charter = service.create_charter(
        session_id=session["session_id"], topic_id=topic["id"], claim_scope="bounded",
        objective={"primary": "sharpe"}, axes={"universe": ["unresolved_base"]},
        budget={"max_experiments": 2}, stop_rules={"on_exhausted": "stop_scoped"},
    )
    with pytest.raises(IntakeRejected, match="protocol_cell_id"):
        service.propose_experiment(
            session_id=session["session_id"], title="计划外实验", topic_id=topic["id"],
            evaluation_module="portfolio_backtest@1", spec=spec,
            hypothesis="计划课题不能追加无格实验", auto_queue=False,
        )

    protocol = service.create_protocol(
        session_id=session["session_id"], charter_id=charter["id"],
        cells=[_cell(spec, "计划内合法实验的假设")],
    )
    linked = service.propose_experiment(
        session_id=session["session_id"], title="计划内实验", topic_id=topic["id"],
        evaluation_module="portfolio_backtest@1", spec=spec,
        hypothesis="计划内合法实验的假设", protocol_cell_id=protocol["cells"][0]["id"],
        auto_queue=False,
    )
    other = service.propose_topic(
        session_id=session["session_id"], title="其他课题", question="移动目标"
    )
    with pytest.raises(ResearchError, match="linked experiments cannot move"):
        service.append_experiment_to_topic(
            experiment_id=linked["id"], topic_id=other["id"],
            session_id=session["session_id"],
        )

    other_spec = _spec(env["base"], "2024-11-30")
    unplanned = service.propose_experiment(
        session_id=session["session_id"], title="旧式无格实验", topic_id=other["id"],
        evaluation_module="portfolio_backtest@1", spec=other_spec,
        hypothesis="旧课题允许无格实验的假设", auto_queue=False, allow_duplicate=True,
    )
    with pytest.raises(ResearchError, match="cannot move into a planned topic"):
        service.append_experiment_to_topic(
            experiment_id=unplanned["id"], topic_id=topic["id"],
            session_id=session["session_id"],
        )
    moved = service.append_experiment_to_topic(
        experiment_id=unplanned["id"], topic_id=other["id"],
        session_id=session["session_id"],
    )
    assert moved["topic_id"] == other["id"]


def test_superseded_required_cells_do_not_block_bounded(env):
    service, session, topic = env["service"], env["session"], env["topic"]
    spec1, spec2 = _spec(env["base"]), _spec(env["base"], "2024-12-31")
    charter = service.create_charter(
        session_id=session["session_id"], topic_id=topic["id"], claim_scope="bounded",
        objective={"primary": "mdd_reduction"}, axes={"universe": ["unresolved_base"]},
        budget={"max_experiments": 1}, stop_rules={"on_exhausted": "stop_scoped"},
    )
    old_protocol = service.create_protocol(
        session_id=session["session_id"], charter_id=charter["id"],
        cells=[_cell(spec1, "旧版本必须完成但尚未执行的假设")],
    )
    new_protocol = service.create_protocol(
        session_id=session["session_id"], charter_id=charter["id"],
        cells=[_cell(spec2, "新版本替代旧格后的当前假设")], supersedes=old_protocol["id"],
    )
    current = service.propose_experiment(
        session_id=session["session_id"], title="当前版本实验", topic_id=topic["id"],
        evaluation_module="portfolio_backtest@1", spec=spec2,
        hypothesis="新版本替代旧格后的当前假设",
        protocol_cell_id=new_protocol["cells"][0]["id"], auto_queue=False,
    )
    _confirm(env, current)
    coverage = service.coverage_topic(topic_id=topic["id"])
    assert coverage["planned_cells"][0]["active"] is False
    assert coverage["planned_cells"][1]["active"] is True
    assert coverage["summary"]["required_cells"]["open"] == 0
    assert coverage["summary"]["bounded_coverage_ok"] is True


def test_unplanned_nonreproduction_blocks_bounded_and_scope_cannot_expand(env):
    service, session, topic = env["service"], env["session"], env["topic"]
    spec = _spec(env["base"])
    legacy = service.propose_experiment(
        session_id=session["session_id"], title="计划建立前的无格实验", topic_id=topic["id"],
        evaluation_module="portfolio_backtest@1", spec=spec,
        hypothesis="计划建立前的历史无格实验", auto_queue=False,
    )
    charter = service.create_charter(
        session_id=session["session_id"], topic_id=topic["id"], claim_scope="local",
        objective={"primary": "sharpe"}, axes={"universe": ["unresolved_base"]},
        budget={"max_experiments": 1}, stop_rules={"on_exhausted": "stop_scoped"},
    )
    service.create_protocol(
        session_id=session["session_id"], charter_id=charter["id"],
        cells=[_cell(spec, "当前计划格假设")],
    )
    assert legacy["id"]
    coverage = service.coverage_topic(topic_id=topic["id"])
    assert coverage["summary"]["bounded_coverage_ok"] is False
    with pytest.raises(TopicError, match="exceeds charter scope"):
        service.conclude_topic(
            topic_id=topic["id"], conclusion="试图扩大结论范围",
            session_id=session["session_id"], claim_scope="bounded",
        )

def test_rejected_intake_does_not_block_bounded(env):
    service, session, topic = env["service"], env["session"], env["topic"]
    spec = _spec(env["base"])
    charter = service.create_charter(
        session_id=session["session_id"], topic_id=topic["id"], claim_scope="bounded",
        objective={"primary": "sharpe"}, axes={"universe": ["unresolved_base"]},
        budget={"max_experiments": 1}, stop_rules={"on_exhausted": "stop_scoped"},
    )
    cell = _cell(spec, "因数据缺口明确跳过的计划格")
    cell["skip_reason"] = "历史数据不足，允许作为有界缺口留痕"
    service.create_protocol(
        session_id=session["session_id"], charter_id=charter["id"], cells=[cell],
    )
    with pytest.raises(IntakeRejected, match="protocol_cell_id"):
        service.propose_experiment(
            session_id=session["session_id"], title="无格入口拒绝", topic_id=topic["id"],
            evaluation_module="portfolio_backtest@1", spec=spec,
            hypothesis="这条入口拒绝不应永久卡关题", auto_queue=False,
        )
    coverage = service.coverage_topic(topic_id=topic["id"])
    assert coverage["summary"]["required_cells"]["skipped"] == 1
    assert coverage["summary"]["bounded_coverage_ok"] is True


def test_topic_move_has_queued_guard_against_races(env, monkeypatch):
    service, session, topic = env["service"], env["session"], env["topic"]
    spec = _spec(env["base"])
    other = service.propose_topic(
        session_id=session["session_id"], title="移动目标课题", question="验证并发守卫"
    )
    exp = service.propose_experiment(
        session_id=session["session_id"], title="待移动实验", topic_id=topic["id"],
        evaluation_module="portfolio_backtest@1", spec=spec,
        hypothesis="移动时状态被并发改变", auto_queue=False,
    )
    from research import api as api_module
    from research import topics as topics_module

    original = topics_module.require_open_topic

    def race(db, topic_id):
        lifecycle.transition(db, exp["id"], "running")
        return original(db, topic_id)

    monkeypatch.setattr(api_module.topics, "require_open_topic", race)
    with pytest.raises(ResearchError, match="lost the race"):
        service.append_experiment_to_topic(
            experiment_id=exp["id"], topic_id=other["id"],
            session_id=session["session_id"],
        )
    assert service.get_experiment(exp["id"])["topic_id"] == topic["id"]

def test_topic_move_rechecks_target_open_inside_write_transaction(env, monkeypatch):
    service, session, topic = env["service"], env["session"], env["topic"]
    spec = _spec(env["base"])
    other = service.propose_topic(
        session_id=session["session_id"], title="将被并发关闭的课题", question="验证目标状态重读"
    )
    exp = service.propose_experiment(
        session_id=session["session_id"], title="待移动实验", topic_id=topic["id"],
        evaluation_module="portfolio_backtest@1", spec=spec,
        hypothesis="目标课题在移动前被关闭", auto_queue=False,
    )
    from research import api as api_module
    from research import topics as topics_module

    original = topics_module.require_open_topic

    def close_after_check(db, topic_id):
        result = original(db, topic_id)
        with db.connect() as conn:
            conn.execute(
                "UPDATE research_topics SET status = 'concluded', conclusion = '模拟并发关题' WHERE id = ?",
                (topic_id,),
            )
        return result

    monkeypatch.setattr(api_module.topics, "require_open_topic", close_after_check)
    with pytest.raises(ResearchError, match="target topic is not open"):
        service.append_experiment_to_topic(
            experiment_id=exp["id"], topic_id=other["id"],
            session_id=session["session_id"],
        )
    assert service.get_experiment(exp["id"])["topic_id"] == topic["id"]
