"""Research Charter / Batch Protocol 服务面测试。

所有用例都在 tmp_path 下新建 SQLite 数据库，不读取或写入生产台账。
"""

from __future__ import annotations

import sqlite3

import pytest

from data.storage.db import Database
from research import plans, sessions, topics
from research.errors import ResearchError
from research.ledger import alloc_id, dumps, row_to_dict

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "research-plans.db")


@pytest.fixture
def session(db):
    return sessions.register_session(db, "ai", label="plans-test", channel="test")


@pytest.fixture
def topic(db, session):
    return topics.create_topic(
        db,
        session_id=session["session_id"],
        title="计划协议测试",
        question="计划单元是否约束实验归属与 spec？",
    )


def _make_charter(db, session, topic, **overrides):
    kwargs = {
        "session_id": session["session_id"],
        "topic_id": topic["id"],
        "claim_scope": "bounded",
        "objective": {"primary": "检验信号在既定范围内是否有效"},
        "axes": {"horizontal": ["universe"], "vertical": ["window"]},
        "budget": {"max_experiments": 3},
        "stop_rules": {"max_failures": 2},
    }
    kwargs.update(overrides)
    return plans.create_charter(db, **kwargs)


def _cell(**overrides):
    cell = {
        "family_key": "momentum-core",
        "role": "anchor",
        "evaluation_module": "distribution@1",
        "hypothesis": "动量分布在不同标的之间具有可比较性",
        "dimensions": {"axis": "baseline"},
        "planned_spec": {
            "metric": "momentum_20",
            "universe": ["510500.SS", "510300.SS"],
            "criterion": {"threshold": 1.23456},
        },
        "required": True,
        "condition_text": "始终执行",
        "expected_information": "判断动量分布是否稳定",
        "skip_reason": "",
    }
    cell.update(overrides)
    return cell


def _make_protocol(db, session, charter, cells=None, **overrides):
    kwargs = {
        "session_id": session["session_id"],
        "charter_id": charter["id"],
        "cells": [_cell()] if cells is None else cells,
    }
    kwargs.update(overrides)
    return plans.create_protocol(db, **kwargs)


def _insert_experiment(
    conn,
    session,
    topic,
    *,
    spec=None,
    evaluation_module="distribution@1",
    is_reproduction=0,
):
    experiment_id = alloc_id(conn, "research_experiments", "E", width=4)
    if spec is None:
        spec = _cell()["planned_spec"]
    conn.execute(
        """INSERT INTO research_experiments
           (id, title, owner_session, created_by, topic_id, evaluation_module,
            subject_key, spec_json, hypothesis, status, attempt_index, is_reproduction)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 1, ?)""",
        (
            experiment_id,
            "计划单元实验",
            session["session_id"],
            session["kind"],
            topic["id"],
            evaluation_module,
            experiment_id,
            dumps(spec),
            "用于验证计划协议链接的实验假设",
            is_reproduction,
        ),
    )
    return experiment_id


def _make_experiment(db, session, topic, **kwargs):
    with db.connect() as conn:
        experiment_id = _insert_experiment(conn, session, topic, **kwargs)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM research_experiments WHERE id = ?", (experiment_id,)
        ).fetchone()
    return row_to_dict(row)


def test_create_charter_decodes_json_and_increments_version(db, session, topic):
    first = _make_charter(db, session, topic)
    assert first["version"] == 1
    assert first["id"]
    assert first["created_by"] == session["session_id"]
    assert first["objective"]["primary"] == "检验信号在既定范围内是否有效"
    assert first["axes"]["horizontal"] == ["universe"]
    assert first["budget"] == {"max_experiments": 3}
    assert first["stop_rules"] == {"max_failures": 2}
    assert first["approval"] == {}

    second = _make_charter(
        db,
        session,
        topic,
        claim_scope="general",
        supersedes=first["id"],
        approval={"approved_by": "human-reviewer"},
    )
    assert second["version"] == 2
    assert second["supersedes"] == first["id"]
    assert second["claim_scope"] == "general"
    assert second["approval"] == {"approved_by": "human-reviewer"}
    assert plans.get_charter(db, second["id"])["version"] == 2
    assert plans.get_charter(db, "missing") is None
    assert [c["id"] for c in plans.list_charters(db, topic_id=topic["id"])] == [
        first["id"],
        second["id"],
    ]


def test_create_charter_rejects_invalid_scope_objective_and_budget(db, session, topic):
    for scope in (None, "", "global"):
        with pytest.raises(ResearchError, match="claim_scope"):
            _make_charter(db, session, topic, claim_scope=scope)
    for objective in (None, {}, {"primary": "  "}, "not-an-object"):
        with pytest.raises(ResearchError, match="objective.primary"):
            _make_charter(db, session, topic, objective=objective)
    for budget in (
        None,
        {},
        {"max_experiments": 0},
        {"max_experiments": -1},
        {"max_experiments": True},
        {"max_experiments": 1.5},
    ):
        with pytest.raises(ResearchError, match="max_experiments"):
            _make_charter(db, session, topic, budget=budget)
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM research_charters").fetchone()[0] == 0


def test_create_protocol_assigns_cell_ids_and_increments_version(db, session, topic):
    charter = _make_charter(db, session, topic)
    first = _make_protocol(
        db,
        session,
        charter,
        cells=[_cell(), _cell(family_key="smoke", role="smoke", required=False)],
        trigger_experiment_ids=["E-SEED"],
    )
    assert first["version"] == 1
    assert first["planned_trials"] == 2
    assert first["created_by"] == session["session_id"]
    assert first["trigger_experiment_ids"] == ["E-SEED"]
    assert len({cell["id"] for cell in first["cells"]}) == 2
    assert all(cell["id"] for cell in first["cells"])

    stored = plans.get_protocol_cell(db, first["cells"][0]["id"])
    assert stored["planned_spec"] == _cell()["planned_spec"]
    assert stored["dimensions"] == {"axis": "baseline"}
    assert stored["required"] is True
    assert plans.get_protocol_cell(db, first["cells"][1]["id"])["required"] is False

    second = _make_protocol(db, session, charter, supersedes=first["id"])
    assert second["version"] == 2
    assert second["supersedes"] == first["id"]
    assert [p["version"] for p in plans.list_protocols(db, charter_id=charter["id"])] == [1, 2]
    assert len(plans.list_protocols(db, topic_id=topic["id"])) == 2
    assert plans.get_protocol(db, second["id"])["cells"][0]["protocol_id"] == second["id"]
    assert plans.get_protocol(db, "missing") is None
    assert plans.get_protocol_cell(db, "missing") is None


def test_create_protocol_validates_every_required_cell_field_atomically(db, session, topic):
    charter = _make_charter(db, session, topic)
    required_fields = (
        "family_key",
        "role",
        "evaluation_module",
        "hypothesis",
        "planned_spec",
        "required",
        "expected_information",
    )
    for field in required_fields:
        cell = _cell()
        del cell[field]
        with pytest.raises(ResearchError, match=field):
            _make_protocol(db, session, charter, cells=[cell])

    with pytest.raises(ResearchError, match="role"):
        _make_protocol(db, session, charter, cells=[_cell(role="unsupported")])
    with pytest.raises(ResearchError, match="platform"):
        _make_protocol(db, session, charter, cells=[_cell(id="caller-selected")])
    with pytest.raises(ResearchError, match="at least one"):
        _make_protocol(db, session, charter, cells=[])
    with pytest.raises(ResearchError, match="role"):
        _make_protocol(db, session, charter, cells=[_cell(), _cell(role="bad")])
    assert plans.list_protocols(db) == []
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM research_protocol_cells").fetchone()[0] == 0


def test_validate_cell_matches_topic_module_and_normalized_spec(db, session, topic):
    charter = _make_charter(db, session, topic)
    protocol = _make_protocol(db, session, charter)
    cell_id = protocol["cells"][0]["id"]
    equivalent_spec = {
        "criterion": {"threshold": 1.23457},  # 与计划值均规范化为四位小数
        "universe": ["510300.SS", "510500.SS"],  # 列表顺序不影响规范化签名
        "metric": "  momentum_20  ",
    }
    validated = plans.validate_cell_for_experiment(
        db,
        protocol_cell_id=cell_id,
        topic_id=topic["id"],
        evaluation_module="distribution@1",
        spec=equivalent_spec,
    )
    assert validated["id"] == cell_id
    assert validated["topic_id"] == topic["id"]

    other_topic = topics.create_topic(
        db, session_id=session["session_id"], title="其他课题", question="不应跨课题链接？"
    )
    with pytest.raises(ResearchError, match="topic"):
        plans.validate_cell_for_experiment(
            db,
            protocol_cell_id=cell_id,
            topic_id=other_topic["id"],
            evaluation_module="distribution@1",
            spec=equivalent_spec,
        )
    with pytest.raises(ResearchError, match="evaluation_module"):
        plans.validate_cell_for_experiment(
            db,
            protocol_cell_id=cell_id,
            topic_id=topic["id"],
            evaluation_module="distribution@2",
            spec=equivalent_spec,
        )
    with pytest.raises(ResearchError, match="spec"):
        plans.validate_cell_for_experiment(
            db,
            protocol_cell_id=cell_id,
            topic_id=topic["id"],
            evaluation_module="distribution@1",
            spec={**equivalent_spec, "metric": "atr_pct"},
        )
    with pytest.raises(ResearchError, match="not found"):
        plans.validate_cell_for_experiment(
            db,
            protocol_cell_id="missing",
            topic_id=topic["id"],
            evaluation_module="distribution@1",
            spec=equivalent_spec,
        )


def test_holdout_role_does_not_relax_protocol_validation(db, session, topic):
    charter = _make_charter(db, session, topic)
    protocol = _make_protocol(db, session, charter, cells=[_cell(role="holdout")])
    with pytest.raises(ResearchError, match="spec"):
        plans.validate_cell_for_experiment(
            db,
            protocol_cell_id=protocol["cells"][0]["id"],
            topic_id=topic["id"],
            evaluation_module="distribution@1",
            spec={"metric": "atr_pct"},
        )


def test_link_uses_callers_transaction_and_rejects_duplicate_links(db, session, topic):
    charter = _make_charter(db, session, topic)
    protocol = _make_protocol(db, session, charter, cells=[_cell(), _cell(family_key="other")])
    first_cell, second_cell = protocol["cells"]

    with db.connect() as conn:
        experiment_id = _insert_experiment(conn, session, topic)
        link = plans.link_experiment_to_cell(
            db,
            experiment_id=experiment_id,
            protocol_cell_id=first_cell["id"],
            conn=conn,
        )
        assert link["experiment_id"] == experiment_id
        assert link["family_key"] == first_cell["family_key"]
        assert link["role"] == "anchor"
        assert conn.execute(
            "SELECT COUNT(*) FROM research_experiment_protocol_links"
        ).fetchone()[0] == 1

    with pytest.raises(ResearchError, match="already linked"):
        plans.link_experiment_to_cell(
            db, experiment_id=experiment_id, protocol_cell_id=first_cell["id"]
        )
    with pytest.raises(ResearchError, match="already linked"):
        plans.link_experiment_to_cell(
            db, experiment_id=experiment_id, protocol_cell_id=second_cell["id"]
        )
    with db.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM research_experiment_protocol_links"
        ).fetchone()[0] == 1


def test_link_revalidates_cell_and_leaves_no_orphan_link(db, session, topic):
    charter = _make_charter(db, session, topic)
    protocol = _make_protocol(db, session, charter)
    experiment = _make_experiment(db, session, topic, spec={"metric": "atr_pct"})
    with pytest.raises(ResearchError, match="spec"):
        plans.link_experiment_to_cell(
            db,
            experiment_id=experiment["id"],
            protocol_cell_id=protocol["cells"][0]["id"],
        )
    with db.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM research_experiment_protocol_links"
        ).fetchone()[0] == 0


def test_link_enforces_charter_budget_and_reproductions_do_not_consume_it(
    db, session, topic
):
    charter = _make_charter(db, session, topic, budget={"max_experiments": 2})
    cells = [_cell(family_key=f"family-{index}") for index in range(5)]
    protocol = _make_protocol(db, session, charter, cells=cells)

    first = _make_experiment(db, session, topic)
    plans.link_experiment_to_cell(
        db, experiment_id=first["id"], protocol_cell_id=protocol["cells"][0]["id"]
    )
    reproduction = _make_experiment(db, session, topic, is_reproduction=1)
    plans.link_experiment_to_cell(
        db,
        experiment_id=reproduction["id"],
        protocol_cell_id=protocol["cells"][1]["id"],
    )
    second = _make_experiment(db, session, topic)
    plans.link_experiment_to_cell(
        db, experiment_id=second["id"], protocol_cell_id=protocol["cells"][2]["id"]
    )

    over_budget = _make_experiment(db, session, topic)
    with pytest.raises(ResearchError, match="max_experiments"):
        plans.link_experiment_to_cell(
            db,
            experiment_id=over_budget["id"],
            protocol_cell_id=protocol["cells"][3]["id"],
        )

    # 数据库行标记的复现可在预算已满时追加审计链接，不消耗新实验预算。
    explicit_reproduction = _make_experiment(db, session, topic, is_reproduction=1)
    plans.link_experiment_to_cell(
        db,
        experiment_id=explicit_reproduction["id"],
        protocol_cell_id=protocol["cells"][4]["id"],
    )
    forged = _make_experiment(db, session, topic, is_reproduction=0)
    with pytest.raises(TypeError):
        plans.link_experiment_to_cell(
            db,
            experiment_id=forged["id"],
            protocol_cell_id=protocol["cells"][4]["id"],
            is_reproduction=True,
        )
    with db.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM research_experiment_protocol_links"
        ).fetchone()[0] == 4


def test_charter_versions_require_latest_supersession_and_human_budget_change(db, session, topic):
    first = _make_charter(db, session, topic, budget={"max_experiments": 1})
    with pytest.raises(ResearchError, match="supersede"):
        _make_charter(db, session, topic)
    with pytest.raises(ResearchError, match="human session"):
        _make_charter(
            db, session, topic, supersedes=first["id"], budget={"max_experiments": 2}
        )
    human = sessions.get_or_create_default_human_session(db)
    second = _make_charter(
        db, human, topic, supersedes=first["id"], budget={"max_experiments": 2}
    )
    assert second["version"] == 2

    _make_protocol(db, session, first)
    second_protocol = _make_protocol(db, session, second)
    first_exp = _make_experiment(db, session, topic)
    plans.link_experiment_to_cell(
        db, experiment_id=first_exp["id"], protocol_cell_id=second_protocol["cells"][0]["id"]
    )
    second_exp = _make_experiment(db, session, topic)
    plans.link_experiment_to_cell(
        db, experiment_id=second_exp["id"], protocol_cell_id=second_protocol["cells"][0]["id"]
    )
    third_exp = _make_experiment(db, session, topic)
    with pytest.raises(ResearchError, match="max_experiments=2"):
        plans.link_experiment_to_cell(
            db, experiment_id=third_exp["id"], protocol_cell_id=second_protocol["cells"][0]["id"]
        )


def test_link_rejects_superseded_cells_and_nonqueued_experiments(db, session, topic):
    charter = _make_charter(db, session, topic)
    old_protocol = _make_protocol(db, session, charter)
    new_protocol = _make_protocol(db, session, charter, supersedes=old_protocol["id"])
    queued = _make_experiment(db, session, topic)
    with pytest.raises(ResearchError, match="superseded protocol"):
        plans.link_experiment_to_cell(
            db, experiment_id=queued["id"], protocol_cell_id=old_protocol["cells"][0]["id"]
        )
    reproduction = _make_experiment(db, session, topic, is_reproduction=1)
    link = plans.link_experiment_to_cell(
        db, experiment_id=reproduction["id"], protocol_cell_id=old_protocol["cells"][0]["id"]
    )
    assert link["protocol_cell_id"] == old_protocol["cells"][0]["id"]

    completed = _make_experiment(db, session, topic)
    with db.connect() as conn:
        conn.execute(
            "UPDATE research_experiments SET status = 'verdicted' WHERE id = ?",
            (completed["id"],),
        )
    with pytest.raises(ResearchError, match="only queued"):
        plans.link_experiment_to_cell(
            db, experiment_id=completed["id"], protocol_cell_id=new_protocol["cells"][0]["id"]
        )


def test_plan_records_are_insert_only(db, session, topic):
    charter = _make_charter(db, session, topic)
    protocol = _make_protocol(db, session, charter)
    cell_id = protocol["cells"][0]["id"]
    experiment = _make_experiment(db, session, topic)
    plans.link_experiment_to_cell(
        db, experiment_id=experiment["id"], protocol_cell_id=cell_id
    )

    updates = (
        ("research_charters", "objective_json = '{}'", "id", charter["id"]),
        ("research_batch_protocols", "planned_trials = 99", "id", protocol["id"]),
        ("research_protocol_cells", "hypothesis = 'changed'", "id", cell_id),
        (
            "research_experiment_protocol_links",
            "family_key = 'changed'",
            "experiment_id",
            experiment["id"],
        ),
    )
    with db.connect() as conn:
        for table, assignment, key, value in updates:
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(f"UPDATE {table} SET {assignment} WHERE {key} = ?", (value,))
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(f"DELETE FROM {table} WHERE {key} = ?", (value,))
