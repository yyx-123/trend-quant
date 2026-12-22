"""研究批评评审（ReviewAssessment）的校验与追加式留痕。

评审只记录 AI 对覆盖、替代解释与下一步动作的判断，不执行动作；尤其
holdout_requested 只是请求标记，本模块绝不发放或消费 holdout token。
样本外放行仍只能由人工通过 research.holdout 的既有服务面完成。

本模块不依赖 coverage.py。若未来需要组装覆盖输入，应只在辅助函数中
动态导入 research.coverage，避免评审落库与覆盖计算形成循环依赖。
"""

from __future__ import annotations

from research.errors import LifecycleError, TopicError
from research.ledger import alloc_id, dumps, loads, row_to_dict, rows_to_dicts
from research.sessions import require_session

NEXT_ACTION_KINDS = frozenset(
    {
        "run_planned_cells",
        "refine_cell",
        "revise_plan",
        "rerun_failed",
        "stop_scoped",
    }
)

_REQUIRED_FIELDS = (
    "covered_cell_ids",
    "missing_critical_cell_ids",
    "alternative_explanations",
    "next_action",
    "claim_limit",
    "holdout_requested",
)


def _string_list(value, *, field: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of strings")  # noqa: TRY004
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{field} must contain only non-empty strings")
    return value


def validate_assessment(assessment: dict, *, allowed_cell_ids=None) -> dict:
    """校验并返回 ReviewAssessment；不修改调用方传入的对象。

    allowed_cell_ids=None 表示只做结构校验。传入集合（包括空集合）时，
    next_action.cell_ids 的每一项都必须是该协议已有的 cell id。
    holdout_requested 必须是真正的 JSON 布尔值，不能用 0/1 或字符串代替。
    """
    if not isinstance(assessment, dict):
        raise ValueError("assessment must be a dict")  # noqa: TRY004

    missing = [field for field in _REQUIRED_FIELDS if field not in assessment]
    if missing:
        raise ValueError(f"assessment missing required fields: {', '.join(missing)}")

    _string_list(assessment["covered_cell_ids"], field="covered_cell_ids")
    _string_list(
        assessment["missing_critical_cell_ids"], field="missing_critical_cell_ids"
    )
    _string_list(
        assessment["alternative_explanations"], field="alternative_explanations"
    )
    if not isinstance(assessment["claim_limit"], str):
        raise ValueError("claim_limit must be a string")  # noqa: TRY004
    if type(assessment["holdout_requested"]) is not bool:
        raise ValueError("holdout_requested must be an explicit boolean")

    next_action = assessment["next_action"]
    if not isinstance(next_action, dict):
        raise ValueError("next_action must be a dict")  # noqa: TRY004
    kind = next_action.get("kind")
    if kind not in NEXT_ACTION_KINDS:
        allowed = ", ".join(sorted(NEXT_ACTION_KINDS))
        raise ValueError(f"invalid next_action.kind: {kind!r} (allowed: {allowed})")

    if "cell_ids" in next_action:
        cell_ids = _string_list(next_action["cell_ids"], field="next_action.cell_ids")
        if allowed_cell_ids is not None:
            allowed = frozenset(allowed_cell_ids)
            outside = [cell_id for cell_id in cell_ids if cell_id not in allowed]
            if outside:
                raise ValueError(
                    "next_action.cell_ids outside allowed_cell_ids: "
                    + ", ".join(outside)
                )

    return assessment


def record_review(
    db,
    *,
    session_id: str,
    topic_id: str,
    protocol_id: str,
    input_experiment_ids: list[str],
    reviewer_model: str,
    skill_git_hash: str,
    assessment: dict,
    input_hash: str = "",
    evidence_receipts: list[dict] | None = None,
) -> dict:
    """校验并追加一条研究评审，返回完整行（含解码后的 JSON 字段）。

    协议必须经其 charter 归属于 topic_id；每个输入实验也必须属于该课题
    且已到达 verdicted。所有数据库校验和 INSERT 位于同一事务中，失败时
    不写评审。本函数即使看到 holdout_requested=True 也只记录请求，绝不
    调用 holdout token 的发放接口。
    """
    session = require_session(db, session_id)
    experiment_ids = _string_list(
        input_experiment_ids, field="input_experiment_ids"
    )
    from research.evidence_service import EvidenceService, PROJECTION_VERSION, content_hash

    receipts = list(evidence_receipts or [])
    evidence_service = EvidenceService(db)
    for receipt in receipts:
        evidence_service.verify_receipt(receipt)
        if receipt.get("experiment_id") not in experiment_ids:
            raise ValueError("evidence receipt experiment was not declared as review input")
    input_hash = input_hash or content_hash({
        "topic_id": topic_id, "protocol_id": protocol_id,
        "experiment_ids": experiment_ids, "assessment": assessment,
    })

    with db.connect() as conn:
        topic = conn.execute(
            "SELECT id FROM research_topics WHERE id = ?", (topic_id,)
        ).fetchone()
        if topic is None:
            raise TopicError(f"topic not found: {topic_id}")

        protocol = conn.execute(
            """SELECT c.topic_id
               FROM research_batch_protocols p
               JOIN research_charters c ON c.id = p.charter_id
               WHERE p.id = ?""",
            (protocol_id,),
        ).fetchone()
        if protocol is None:
            raise TopicError(f"protocol not found: {protocol_id}")
        if protocol["topic_id"] != topic_id:
            raise TopicError(
                f"protocol {protocol_id} does not belong to topic {topic_id}"
            )

        allowed_cell_ids = [
            row["id"]
            for row in conn.execute(
                """SELECT id FROM research_protocol_cells
                   WHERE protocol_id = ? ORDER BY id""",
                (protocol_id,),
            ).fetchall()
        ]
        validated = validate_assessment(
            assessment, allowed_cell_ids=allowed_cell_ids
        )

        for experiment_id in experiment_ids:
            experiment = conn.execute(
                """SELECT topic_id, status FROM research_experiments
                   WHERE id = ?""",
                (experiment_id,),
            ).fetchone()
            if experiment is None:
                raise TopicError(f"input experiment not found: {experiment_id}")
            if experiment["topic_id"] != topic_id:
                raise TopicError(
                    f"input experiment {experiment_id} does not belong to topic "
                    f"{topic_id}"
                )
            if experiment["status"] != "verdicted":
                raise LifecycleError(
                    f"input experiment {experiment_id} is not verdicted "
                    f"(status={experiment['status']})"
                )

        review_id = alloc_id(conn, "research_reviews", "RV", width=5)
        conn.execute(
            """INSERT INTO research_reviews
               (id, topic_id, protocol_id, input_experiment_ids_json,
                reviewer_session, reviewer_model, skill_git_hash,
                assessment_json, next_action_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                review_id,
                topic_id,
                protocol_id,
                dumps(experiment_ids),
                session["session_id"],
                str(reviewer_model or ""),
                str(skill_git_hash or ""),
                dumps(validated),
                dumps(validated["next_action"]),
            ),
        )
        conn.execute(
            """INSERT INTO research_review_inputs(review_id,input_hash,projection_version)
               VALUES (?,?,?)""",
            (review_id, input_hash, PROJECTION_VERSION),
        )
        for receipt in receipts:
            conn.execute(
                """INSERT INTO research_evidence_access
                   (review_id,experiment_id,run_id,section,cursor,receipt_json,
                    source_evidence_hash,returned_content_hash,request_hash,issued_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    review_id, receipt.get("experiment_id"), receipt.get("run_id"),
                    receipt.get("section"), receipt.get("cursor"), dumps(receipt),
                    receipt.get("source_evidence_hash"), receipt.get("returned_content_hash"),
                    receipt.get("request_hash"), receipt.get("issued_at"),
                ),
            )

    return get_review(db, review_id)


def get_review(db, review_id: str) -> dict | None:
    """按 id 读取一条评审并解码 JSON 字段。"""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM research_reviews WHERE id = ?", (review_id,)
        ).fetchone()
    decoded = _decode(row_to_dict(row))
    if decoded is not None:
        with db.connect() as conn:
            input_row = conn.execute(
                "SELECT * FROM research_review_inputs WHERE review_id=?", (review_id,)
            ).fetchone()
            receipts = conn.execute(
                "SELECT receipt_json FROM research_evidence_access WHERE review_id=? ORDER BY id",
                (review_id,),
            ).fetchall()
        decoded["input_hash"] = input_row["input_hash"] if input_row else ""
        decoded["evidence_receipts"] = [loads(row["receipt_json"], {}) for row in receipts]
    return decoded


def list_reviews(db, topic_id: str) -> list[dict]:
    """按评审 id 升序列出某课题的评审，JSON 字段同步解码。"""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM research_reviews WHERE topic_id = ? ORDER BY id",
            (topic_id,),
        ).fetchall()
    return [get_review(db, row["id"]) for row in rows_to_dicts(rows)]


def _decode(row: dict | None) -> dict | None:
    if row is None:
        return None
    row["input_experiment_ids"] = loads(
        row.get("input_experiment_ids_json"), []
    )
    row["assessment"] = loads(row.get("assessment_json"), {})
    row["next_action"] = loads(row.get("next_action_json"), {})
    return row
