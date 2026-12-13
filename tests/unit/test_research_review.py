"""research.review 的纯校验与 tmp-path SQLite 留痕测试。"""

from __future__ import annotations

import json
import sqlite3

import pytest

from data.storage.db import Database
from research import review, sessions, topics
from research.errors import LifecycleError, SessionRequired, TopicError

pytestmark = pytest.mark.unit


def _assessment(**overrides) -> dict:
    assessment = {
        "covered_cell_ids": ["C1"],
        "missing_critical_cell_ids": ["C2"],
        "alternative_explanations": ["结果也可能来自市场状态变化"],
        "next_action": {"kind": "run_planned_cells", "cell_ids": ["C2"]},
        "claim_limit": "仅支持本课题样本内证据，不外推为普遍规律",
        "holdout_requested": False,
    }
    assessment.update(overrides)
    return assessment


@pytest.fixture
def db(tmp_path):
    """每个数据库用例只构造 tmp_path 下的 SQLite，绝不触碰默认生产库。"""
    return Database(tmp_path / "research-review.db")


@pytest.fixture
def session(db):
    return sessions.register_session(db, "ai", label="review-test")


@pytest.fixture
def topic(db, session):
    return topics.create_topic(
        db,
        session_id=session["session_id"],
        title="评审测试课题",
        question="评审留痕是否完整且受归属约束？",
    )


def _insert_protocol(
    db,
    *,
    topic_id: str,
    session_id: str,
    protocol_id: str = "BP001",
    cell_ids=("C1", "C2"),
) -> str:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_charters
               (id, topic_id, version, claim_scope, objective_json, axes_json,
                budget_json, stop_rules_json, created_by)
               VALUES (?, ?, 1, 'bounded', '{}', '{}', '{}', '{}', ?)""",
            (f"CH-{protocol_id}", topic_id, session_id),
        )
        conn.execute(
            """INSERT INTO research_batch_protocols
               (id, charter_id, version, planned_trials, created_by)
               VALUES (?, ?, 1, ?, ?)""",
            (protocol_id, f"CH-{protocol_id}", len(cell_ids), session_id),
        )
        for cell_id in cell_ids:
            conn.execute(
                """INSERT INTO research_protocol_cells
                   (id, protocol_id, family_key, role, evaluation_module,
                    hypothesis, planned_spec_json, expected_information)
                   VALUES (?, ?, ?, 'challenge', 'portfolio_backtest@1',
                           '检验替代解释', '{}', '区分竞争解释')""",
                (cell_id, protocol_id, f"family-{cell_id}"),
            )
    return protocol_id


def _insert_experiment(
    db,
    *,
    experiment_id: str,
    topic_id: str,
    session_id: str,
    status: str = "verdicted",
) -> str:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_experiments
               (id, title, owner_session, created_by, topic_id,
                evaluation_module, subject_key, spec_json, hypothesis, status)
               VALUES (?, ?, ?, 'ai', ?, 'portfolio_backtest@1',
                       ?, '{}', '已有完整判定的输入实验', ?)""",
            (
                experiment_id,
                f"实验 {experiment_id}",
                session_id,
                topic_id,
                f"subject-{experiment_id}",
                status,
            ),
        )
    return experiment_id


def _record(db, session, topic, protocol_id="BP001", **overrides) -> dict:
    kwargs = {
        "session_id": session["session_id"],
        "topic_id": topic["id"],
        "protocol_id": protocol_id,
        "input_experiment_ids": ["E0001"],
        "reviewer_model": "test-reviewer@1",
        "skill_git_hash": "abc123",
        "assessment": _assessment(),
    }
    kwargs.update(overrides)
    return review.record_review(db, **kwargs)


@pytest.mark.parametrize(
    "kind",
    [
        "run_planned_cells",
        "refine_cell",
        "revise_plan",
        "rerun_failed",
        "stop_scoped",
    ],
)
def test_validate_assessment_accepts_supported_action_kinds(kind):
    assessment = _assessment(next_action={"kind": kind, "cell_ids": ["C1"]})
    assert review.validate_assessment(
        assessment, allowed_cell_ids={"C1", "C2"}
    ) is assessment


@pytest.mark.parametrize(
    "field",
    [
        "covered_cell_ids",
        "missing_critical_cell_ids",
        "alternative_explanations",
        "next_action",
        "claim_limit",
        "holdout_requested",
    ],
)
def test_validate_assessment_requires_all_fields(field):
    assessment = _assessment()
    del assessment[field]
    with pytest.raises(ValueError, match=field):
        review.validate_assessment(assessment)


@pytest.mark.parametrize("value", [0, 1, "true", "false", None])
def test_validate_assessment_requires_explicit_boolean_holdout(value):
    with pytest.raises(ValueError, match="explicit boolean"):
        review.validate_assessment(_assessment(holdout_requested=value))


def test_validate_assessment_rejects_invalid_action_shape_and_kind():
    with pytest.raises(ValueError, match="next_action must be a dict"):
        review.validate_assessment(_assessment(next_action="stop_scoped"))
    with pytest.raises(ValueError, match="invalid next_action.kind"):
        review.validate_assessment(_assessment(next_action={"kind": "auto_holdout"}))


def test_validate_assessment_enforces_optional_cell_ids_only_when_supplied():
    assessment = _assessment(next_action={"kind": "refine_cell"})
    assert review.validate_assessment(assessment, allowed_cell_ids=set()) is assessment

    assessment = _assessment(
        next_action={"kind": "refine_cell", "cell_ids": ["C1", "OTHER"]}
    )
    with pytest.raises(ValueError, match="OTHER"):
        review.validate_assessment(assessment, allowed_cell_ids={"C1"})
    with pytest.raises(ValueError, match="C1"):
        review.validate_assessment(assessment, allowed_cell_ids=set())

    # None 表示调用方只做结构校验；record_review 会额外传入协议真实单元集合。
    assert review.validate_assessment(assessment) is assessment


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("covered_cell_ids", "C1"),
        ("missing_critical_cell_ids", [""]),
        ("alternative_explanations", [{"reason": "not a string"}]),
        ("claim_limit", {"scope": "local"}),
        ("next_action", {"kind": "refine_cell", "cell_ids": "C1"}),
    ],
)
def test_validate_assessment_rejects_malformed_field_types(field, value):
    with pytest.raises(ValueError):
        review.validate_assessment(_assessment(**{field: value}))


def test_record_review_persists_decoded_assessment_without_holdout_token(
    db, session, topic
):
    _insert_protocol(db, topic_id=topic["id"], session_id=session["session_id"])
    _insert_experiment(
        db,
        experiment_id="E0001",
        topic_id=topic["id"],
        session_id=session["session_id"],
    )
    _insert_experiment(
        db,
        experiment_id="E0002",
        topic_id=topic["id"],
        session_id=session["session_id"],
    )
    assessment = _assessment(
        next_action={"kind": "refine_cell", "cell_ids": ["C2"], "reason": "补充挑战"},
        holdout_requested=True,
    )

    recorded = _record(
        db,
        session,
        topic,
        input_experiment_ids=["E0002", "E0001"],
        assessment=assessment,
    )

    assert recorded["id"] == "RV00001"
    assert recorded["topic_id"] == topic["id"]
    assert recorded["protocol_id"] == "BP001"
    assert recorded["reviewer_session"] == session["session_id"]
    assert recorded["reviewer_model"] == "test-reviewer@1"
    assert recorded["skill_git_hash"] == "abc123"
    assert recorded["input_experiment_ids"] == ["E0002", "E0001"]
    assert recorded["assessment"] == assessment
    assert recorded["next_action"] == assessment["next_action"]
    assert recorded["assessment"]["holdout_requested"] is True
    assert recorded["created_at"]
    assert assessment == _assessment(
        next_action={"kind": "refine_cell", "cell_ids": ["C2"], "reason": "补充挑战"},
        holdout_requested=True,
    )

    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM holdout_tokens").fetchone()[0] == 0
        raw = conn.execute(
            "SELECT input_experiment_ids_json, assessment_json, next_action_json "
            "FROM research_reviews WHERE id = 'RV00001'"
        ).fetchone()
    assert json.loads(raw["input_experiment_ids_json"]) == ["E0002", "E0001"]
    assert json.loads(raw["assessment_json"]) == assessment
    assert json.loads(raw["next_action_json"]) == assessment["next_action"]


def test_record_review_validates_action_cells_against_protocol(db, session, topic):
    _insert_protocol(
        db,
        topic_id=topic["id"],
        session_id=session["session_id"],
        cell_ids=["C1"],
    )
    _insert_experiment(
        db,
        experiment_id="E0001",
        topic_id=topic["id"],
        session_id=session["session_id"],
    )

    with pytest.raises(ValueError, match="NOT-IN-PROTOCOL"):
        _record(
            db,
            session,
            topic,
            assessment=_assessment(
                next_action={
                    "kind": "run_planned_cells",
                    "cell_ids": ["NOT-IN-PROTOCOL"],
                }
            ),
        )
    assert review.list_reviews(db, topic["id"]) == []


def test_record_review_rejects_protocol_from_another_topic(db, session, topic):
    other = topics.create_topic(
        db,
        session_id=session["session_id"],
        title="另一课题",
        question="协议不能串题",
    )
    _insert_protocol(
        db,
        topic_id=other["id"],
        session_id=session["session_id"],
        protocol_id="BP-OTHER",
    )
    _insert_experiment(
        db,
        experiment_id="E0001",
        topic_id=topic["id"],
        session_id=session["session_id"],
    )

    with pytest.raises(TopicError, match="does not belong"):
        _record(db, session, topic, protocol_id="BP-OTHER")
    with pytest.raises(TopicError, match="topic not found"):
        _record(db, session, topic, topic_id="T999")
    with pytest.raises(TopicError, match="protocol not found"):
        _record(db, session, topic, protocol_id="BP-MISSING")
    assert review.list_reviews(db, topic["id"]) == []


def test_record_review_rejects_missing_foreign_and_non_verdicted_inputs(
    db, session, topic
):
    _insert_protocol(db, topic_id=topic["id"], session_id=session["session_id"])
    other = topics.create_topic(
        db,
        session_id=session["session_id"],
        title="另一课题",
        question="输入实验不能串题",
    )
    _insert_experiment(
        db,
        experiment_id="E-FOREIGN",
        topic_id=other["id"],
        session_id=session["session_id"],
    )

    with pytest.raises(TopicError, match="does not belong"):
        _record(db, session, topic, input_experiment_ids=["E-FOREIGN"])
    with pytest.raises(TopicError, match="not found"):
        _record(db, session, topic, input_experiment_ids=["E-MISSING"])

    for index, status in enumerate(
        ("proposed", "rejected_intake", "queued", "running", "evaluating", "failed")
    ):
        experiment_id = f"E-{index}"
        _insert_experiment(
            db,
            experiment_id=experiment_id,
            topic_id=topic["id"],
            session_id=session["session_id"],
            status=status,
        )
        with pytest.raises(LifecycleError, match="not verdicted"):
            _record(db, session, topic, input_experiment_ids=[experiment_id])

    assert review.list_reviews(db, topic["id"]) == []


def test_record_review_requires_existing_session_and_valid_input_id_shape(
    db, session, topic
):
    _insert_protocol(db, topic_id=topic["id"], session_id=session["session_id"])
    _insert_experiment(
        db,
        experiment_id="E0001",
        topic_id=topic["id"],
        session_id=session["session_id"],
    )
    with pytest.raises(SessionRequired):
        _record(db, session, topic, session_id="ai-missing")
    with pytest.raises(ValueError, match="input_experiment_ids"):
        _record(db, session, topic, input_experiment_ids="E0001")
    assert review.list_reviews(db, topic["id"]) == []


def test_record_review_allows_empty_input_and_list_reviews_filters_and_orders(
    db, session, topic
):
    _insert_protocol(db, topic_id=topic["id"], session_id=session["session_id"])
    first = _record(
        db,
        session,
        topic,
        input_experiment_ids=[],
        assessment=_assessment(next_action={"kind": "revise_plan"}),
    )
    second = _record(
        db,
        session,
        topic,
        input_experiment_ids=[],
        assessment=_assessment(next_action={"kind": "stop_scoped"}),
    )
    other = topics.create_topic(
        db,
        session_id=session["session_id"],
        title="另一课题",
        question="列表必须按课题过滤",
    )
    _insert_protocol(
        db,
        topic_id=other["id"],
        session_id=session["session_id"],
        protocol_id="BP-OTHER",
        cell_ids=["OC1", "OC2"],
    )
    _record(
        db,
        session,
        other,
        protocol_id="BP-OTHER",
        input_experiment_ids=[],
        assessment=_assessment(next_action={"kind": "stop_scoped"}),
    )

    rows = review.list_reviews(db, topic["id"])
    assert [row["id"] for row in rows] == [first["id"], second["id"]]
    assert [row["next_action"]["kind"] for row in rows] == [
        "revise_plan",
        "stop_scoped",
    ]
    assert all(row["input_experiment_ids"] == [] for row in rows)
    assert len(review.list_reviews(db, other["id"])) == 1
    assert review.list_reviews(db, "T999") == []


def test_research_reviews_are_insert_only_at_database_boundary(db, session, topic):
    _insert_protocol(db, topic_id=topic["id"], session_id=session["session_id"])
    recorded = _record(db, session, topic, input_experiment_ids=[])

    with db.connect() as conn, pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute(
            "UPDATE research_reviews SET reviewer_model = 'tampered' WHERE id = ?",
            (recorded["id"],),
        )
    with db.connect() as conn, pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute(
            "DELETE FROM research_reviews WHERE id = ?", (recorded["id"],)
        )
    assert review.get_review(db, recorded["id"])["reviewer_model"] == "test-reviewer@1"
