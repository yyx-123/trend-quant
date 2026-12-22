"""Research Charter 与 Batch Protocol 的冻结计划服务面。

Charter 限定课题的主张范围与预算；Protocol 把一次研究展开成不可变的
计划单元。实验只能在 topic、评估模块和规范化 spec 都一致时链接到单元，
链接与预算检查必须在同一个 SQLite 事务内完成。
"""

from __future__ import annotations

import sqlite3

from research.errors import ResearchError
from research.ledger import alloc_id, dumps, loads, row_to_dict
from research.sessions import require_session
from research.topics import require_open_topic

CLAIM_SCOPES = ("local", "bounded", "general")
PROTOCOL_ROLES = (
    "anchor",
    "horizontal",
    "vertical",
    "challenge",
    "confirm",
    "holdout",
    "smoke",
)
_REQUIRED_CELL_FIELDS = (
    "family_key",
    "role",
    "evaluation_module",
    "hypothesis",
    "planned_spec",
    "required",
    "expected_information",
)


class PlanError(ResearchError):
    """Research Charter / Batch Protocol 的输入或约束校验失败。"""


def _json(value, field: str) -> str:
    try:
        return dumps(value)
    except (TypeError, ValueError) as exc:
        raise PlanError(f"{field} must be JSON serializable") from exc


def _required_text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PlanError(f"{field} must be a non-empty string")
    return value.strip()


def _optional_text(value, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PlanError(f"{field} must be a string")
    return value.strip()


def _decode_charter(row) -> dict | None:
    charter = row_to_dict(row)
    if charter is None:
        return None
    charter["objective"] = loads(charter.get("objective_json"), {})
    charter["axes"] = loads(charter.get("axes_json"), {})
    charter["budget"] = loads(charter.get("budget_json"), {})
    charter["stop_rules"] = loads(charter.get("stop_rules_json"), {})
    charter["approval"] = loads(charter.get("approval_json"), {})
    return charter


def _decode_cell(row) -> dict | None:
    cell = row_to_dict(row)
    if cell is None:
        return None
    cell["dimensions"] = loads(cell.get("dimensions_json"), {})
    cell["planned_spec"] = loads(cell.get("planned_spec_json"), {})
    cell["required"] = bool(cell["required"])
    return cell


def _decode_protocol(row) -> dict | None:
    protocol = row_to_dict(row)
    if protocol is None:
        return None
    protocol["trigger_experiment_ids"] = loads(
        protocol.get("trigger_experiment_ids_json"), []
    )
    protocol["cells"] = []
    return protocol


def _get_charter(conn, charter_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM research_charters WHERE id = ?", (charter_id,)
    ).fetchone()
    return _decode_charter(row)


def get_charter(db, charter_id: str) -> dict | None:
    with db.connect() as conn:
        return _get_charter(conn, charter_id)


def list_charters(db, topic_id: str | None = None) -> list[dict]:
    sql = "SELECT * FROM research_charters"
    params: tuple = ()
    if topic_id is not None:
        sql += " WHERE topic_id = ?"
        params = (topic_id,)
    sql += " ORDER BY id"
    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_decode_charter(row) for row in rows]


def _get_cell(conn, protocol_cell_id: str, *, lineage: bool = False) -> dict | None:
    if lineage:
        row = conn.execute(
            """SELECT pc.*, p.charter_id, c.topic_id
               FROM research_protocol_cells pc
               JOIN research_batch_protocols p ON p.id = pc.protocol_id
               JOIN research_charters c ON c.id = p.charter_id
               WHERE pc.id = ?""",
            (protocol_cell_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM research_protocol_cells WHERE id = ?", (protocol_cell_id,)
        ).fetchone()
    return _decode_cell(row)


def get_protocol_cell(db, protocol_cell_id: str) -> dict | None:
    with db.connect() as conn:
        return _get_cell(conn, protocol_cell_id)


def _get_protocol(conn, protocol_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM research_batch_protocols WHERE id = ?", (protocol_id,)
    ).fetchone()
    protocol = _decode_protocol(row)
    if protocol is None:
        return None
    rows = conn.execute(
        "SELECT * FROM research_protocol_cells WHERE protocol_id = ? ORDER BY id",
        (protocol_id,),
    ).fetchall()
    protocol["cells"] = [_decode_cell(cell) for cell in rows]
    return protocol


def get_protocol(db, protocol_id: str) -> dict | None:
    with db.connect() as conn:
        return _get_protocol(conn, protocol_id)


def list_protocols(
    db, charter_id: str | None = None, *, topic_id: str | None = None
) -> list[dict]:
    """按 charter 或 topic 查询协议；返回的每个协议都带冻结 cells。"""
    sql = "SELECT p.id FROM research_batch_protocols p"
    params: list[str] = []
    conditions: list[str] = []
    if topic_id is not None:
        sql += " JOIN research_charters c ON c.id = p.charter_id"
        conditions.append("c.topic_id = ?")
        params.append(topic_id)
    if charter_id is not None:
        conditions.append("p.charter_id = ?")
        params.append(charter_id)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY p.id"
    with db.connect() as conn:
        ids = [row["id"] for row in conn.execute(sql, params).fetchall()]
        return [_get_protocol(conn, protocol_id) for protocol_id in ids]


def create_charter(
    db,
    *,
    session_id: str,
    topic_id: str,
    claim_scope: str,
    objective: dict,
    axes,
    budget: dict,
    stop_rules,
    supersedes: str | None = None,
    approval=None,
) -> dict:
    """冻结一个课题 charter；版本在同一 topic 内原子递增。"""
    session = require_session(db, session_id)
    topic = require_open_topic(db, topic_id)

    scope = str(claim_scope or "").strip()
    if scope not in CLAIM_SCOPES:
        raise PlanError(f"claim_scope must be one of {CLAIM_SCOPES}")
    if not isinstance(objective, dict):
        raise PlanError("objective.primary must be a non-empty string")
    primary = objective.get("primary")
    if not isinstance(primary, str) or not primary.strip():
        raise PlanError("objective.primary must be a non-empty string")
    objective = dict(objective)
    objective["primary"] = primary.strip()

    if not isinstance(budget, dict):
        raise PlanError("budget.max_experiments must be a positive integer")
    max_experiments = budget.get("max_experiments")
    if (
        not isinstance(max_experiments, int)
        or isinstance(max_experiments, bool)
        or max_experiments <= 0
    ):
        raise PlanError("budget.max_experiments must be a positive integer")

    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if supersedes is not None:
            previous = _get_charter(conn, supersedes)
            if previous is None:
                raise PlanError(f"superseded charter not found: {supersedes}")
            if previous["topic_id"] != topic["id"]:
                raise PlanError("superseded charter belongs to a different topic")
        latest_row = conn.execute(
            "SELECT id FROM research_charters WHERE topic_id = ? ORDER BY version DESC LIMIT 1",
            (topic["id"],),
        ).fetchone()
        latest = None if latest_row is None else _get_charter(conn, latest_row["id"])
        if latest is not None:
            if supersedes is None:
                raise PlanError(
                    "a new charter version must explicitly supersede the latest charter"
                )
            if supersedes != latest["id"]:
                raise PlanError("a new charter version must supersede the latest charter")
            if (
                max_experiments != latest["budget"]["max_experiments"]
                and session["kind"] != "human"
            ):
                raise PlanError(
                    "changing charter budget requires a human session"
                )
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS version"
            " FROM research_charters WHERE topic_id = ?",
            (topic["id"],),
        ).fetchone()
        charter_id = alloc_id(conn, "research_charters", "RC", width=4)
        conn.execute(
            """INSERT INTO research_charters
               (id, topic_id, version, claim_scope, objective_json, axes_json,
                budget_json, stop_rules_json, created_by, supersedes, approval_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                charter_id,
                topic["id"],
                int(row["version"]),
                scope,
                _json(objective, "objective"),
                _json(axes, "axes"),
                _json(budget, "budget"),
                _json(stop_rules, "stop_rules"),
                session["session_id"],
                supersedes,
                _json({} if approval is None else approval, "approval"),
            ),
        )
    return get_charter(db, charter_id)


def _normalize_cell(cell, index: int) -> dict:
    if not isinstance(cell, dict):
        raise PlanError(f"cell[{index}] must be an object")
    if "id" in cell:
        raise PlanError(f"cell[{index}].id is platform-assigned; callers must not supply it")
    for field in _REQUIRED_CELL_FIELDS:
        if field not in cell:
            raise PlanError(f"cell[{index}].{field} is required")

    role = _required_text(cell["role"], f"cell[{index}].role")
    if role not in PROTOCOL_ROLES:
        raise PlanError(f"cell[{index}].role must be one of {PROTOCOL_ROLES}")
    planned_spec = cell["planned_spec"]
    if not isinstance(planned_spec, dict):
        raise PlanError(f"cell[{index}].planned_spec must be an object")
    dimensions = cell.get("dimensions", {})
    if not isinstance(dimensions, dict):
        raise PlanError(f"cell[{index}].dimensions must be an object")
    required = cell["required"]
    if isinstance(required, bool):
        required_bool = required
    elif isinstance(required, int) and required in (0, 1):
        required_bool = bool(required)
    else:
        raise PlanError(f"cell[{index}].required must be a boolean")

    return {
        "family_key": _required_text(cell["family_key"], f"cell[{index}].family_key"),
        "role": role,
        "evaluation_module": _required_text(
            cell["evaluation_module"], f"cell[{index}].evaluation_module"
        ),
        "hypothesis": _required_text(
            cell["hypothesis"], f"cell[{index}].hypothesis"
        ),
        "dimensions": dimensions,
        "planned_spec": planned_spec,
        "required": required_bool,
        "condition_text": _optional_text(
            cell.get("condition_text"), f"cell[{index}].condition_text"
        ),
        "expected_information": _required_text(
            cell["expected_information"], f"cell[{index}].expected_information"
        ),
        "skip_reason": _optional_text(
            cell.get("skip_reason"), f"cell[{index}].skip_reason"
        ),
    }


def create_protocol(
    db,
    *,
    session_id: str,
    charter_id: str,
    cells: list[dict],
    supersedes: str | None = None,
    trigger_experiment_ids: list[str] | None = None,
) -> dict:
    """原子冻结 protocol 与全部 cells；cell id 一律由平台分配。"""
    session = require_session(db, session_id)
    if not isinstance(cells, (list, tuple)) or not cells:
        raise PlanError("cells must contain at least one cell")
    normalized_cells = [_normalize_cell(cell, index) for index, cell in enumerate(cells)]
    if trigger_experiment_ids is None:
        trigger_ids = []
    elif isinstance(trigger_experiment_ids, (list, tuple)):
        trigger_ids = list(trigger_experiment_ids)
    else:
        raise PlanError("trigger_experiment_ids must be a list")

    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        charter = _get_charter(conn, charter_id)
        if charter is None:
            raise PlanError(f"charter not found: {charter_id}")
        if supersedes is not None:
            previous = _get_protocol(conn, supersedes)
            if previous is None:
                raise PlanError(f"superseded protocol not found: {supersedes}")
            if previous["charter_id"] != charter_id:
                raise PlanError("superseded protocol belongs to a different charter")
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS version"
            " FROM research_batch_protocols WHERE charter_id = ?",
            (charter_id,),
        ).fetchone()
        protocol_id = alloc_id(conn, "research_batch_protocols", "BP", width=4)
        conn.execute(
            """INSERT INTO research_batch_protocols
               (id, charter_id, version, planned_trials, created_by,
                supersedes, trigger_experiment_ids_json)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                protocol_id,
                charter_id,
                int(row["version"]),
                len(normalized_cells),
                session["session_id"],
                supersedes,
                _json(trigger_ids, "trigger_experiment_ids"),
            ),
        )
        for cell in normalized_cells:
            cell_id = alloc_id(conn, "research_protocol_cells", "PC", width=4)
            conn.execute(
                """INSERT INTO research_protocol_cells
                   (id, protocol_id, family_key, role, evaluation_module,
                    hypothesis, dimensions_json, planned_spec_json, required,
                    condition_text, expected_information, skip_reason)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    cell_id,
                    protocol_id,
                    cell["family_key"],
                    cell["role"],
                    cell["evaluation_module"],
                    cell["hypothesis"],
                    _json(cell["dimensions"], "cell.dimensions"),
                    _json(cell["planned_spec"], "cell.planned_spec"),
                    int(cell["required"]),
                    cell["condition_text"],
                    cell["expected_information"],
                    cell["skip_reason"],
                ),
            )
    return get_protocol(db, protocol_id)


def _spec_signature(evaluation_module: str, spec: dict) -> tuple:
    if not isinstance(spec, dict):
        raise PlanError("spec must be an object")
    # 与实验查重使用完全相同的缺省展开和结构化规范化，避免计划校验出现
    # 另一套“看似相同”的 spec 语义。
    from research import experiments

    expanded = experiments._expand_platform_defaults(spec, evaluation_module)
    return experiments._canonical_spec(expanded)


def _validate_cell_for_experiment(
    conn, *, protocol_cell_id: str, topic_id: str, evaluation_module: str, spec: dict
) -> dict:
    cell = _get_cell(conn, protocol_cell_id, lineage=True)
    if cell is None:
        raise PlanError(f"protocol cell not found: {protocol_cell_id}")
    if cell["topic_id"] != topic_id:
        raise PlanError(
            f"topic mismatch: cell belongs to {cell['topic_id']}, got {topic_id}"
        )
    if cell["evaluation_module"] != evaluation_module:
        raise PlanError(
            "evaluation_module mismatch: "
            f"cell requires {cell['evaluation_module']}, got {evaluation_module}"
        )
    planned_signature = _spec_signature(
        cell["evaluation_module"], cell["planned_spec"]
    )
    actual_signature = _spec_signature(evaluation_module, spec)
    if planned_signature != actual_signature:
        raise PlanError("spec does not exactly match normalized planned_spec")
    from research.preflight import validate_experiment_universe

    validate_experiment_universe(spec, protocol_cell=cell)
    return cell


def validate_cell_for_experiment(
    db,
    *,
    protocol_cell_id: str,
    topic_id: str,
    evaluation_module: str,
    spec: dict,
) -> dict:
    """校验实验是否精确实现计划单元；holdout role 没有任何例外。"""
    with db.connect() as conn:
        return _validate_cell_for_experiment(
            conn,
            protocol_cell_id=protocol_cell_id,
            topic_id=topic_id,
            evaluation_module=evaluation_module,
            spec=spec,
        )


def _link_experiment_to_cell(
    conn, *, experiment_id: str, protocol_cell_id: str
) -> dict:
    experiment = conn.execute(
        "SELECT * FROM research_experiments WHERE id = ?", (experiment_id,)
    ).fetchone()
    if experiment is None:
        raise PlanError(f"experiment not found: {experiment_id}")
    existing = conn.execute(
        "SELECT protocol_cell_id FROM research_experiment_protocol_links"
        " WHERE experiment_id = ?",
        (experiment_id,),
    ).fetchone()
    if existing is not None:
        raise PlanError(
            f"experiment already linked to protocol cell {existing['protocol_cell_id']}:"
            f" {experiment_id}"
        )

    cell = _validate_cell_for_experiment(
        conn,
        protocol_cell_id=protocol_cell_id,
        topic_id=experiment["topic_id"],
        evaluation_module=experiment["evaluation_module"],
        spec=loads(experiment["spec_json"], {}),
    )
    reproduction = bool(experiment["is_reproduction"])
    if not reproduction:
        if experiment["status"] != "queued":
            raise PlanError(
                f"only queued experiments can link to a protocol cell (status={experiment['status']})"
            )
        active_charter = conn.execute(
            "SELECT id FROM research_charters WHERE topic_id = ? ORDER BY version DESC LIMIT 1",
            (cell["topic_id"],),
        ).fetchone()
        if active_charter is None or active_charter["id"] != cell["charter_id"]:
            raise PlanError("cannot link a non-reproduction experiment to a superseded charter cell")
        superseded_protocol = conn.execute(
            "SELECT 1 FROM research_batch_protocols WHERE supersedes = ? LIMIT 1",
            (cell["protocol_id"],),
        ).fetchone()
        if superseded_protocol is not None:
            raise PlanError("cannot link a non-reproduction experiment to a superseded protocol cell")
        latest_row = conn.execute(
            "SELECT id FROM research_charters WHERE topic_id = ? ORDER BY version DESC LIMIT 1",
            (cell["topic_id"],),
        ).fetchone()
        latest = _get_charter(conn, latest_row["id"])
        max_experiments = latest["budget"]["max_experiments"]
        row = conn.execute(
            """SELECT COUNT(*) AS n
               FROM research_experiment_protocol_links l
               JOIN research_protocol_cells pc ON pc.id = l.protocol_cell_id
               JOIN research_batch_protocols p ON p.id = pc.protocol_id
               JOIN research_charters c ON c.id = p.charter_id
               JOIN research_experiments e ON e.id = l.experiment_id
               WHERE c.topic_id = ? AND e.is_reproduction = 0
                 AND e.status <> 'rejected_intake'""",
            (cell["topic_id"],),
        ).fetchone()
        if int(row["n"] or 0) >= int(max_experiments):
            raise PlanError(
                f"charter budget max_experiments={max_experiments} exhausted"
            )

    try:
        conn.execute(
            """INSERT INTO research_experiment_protocol_links
               (experiment_id, protocol_cell_id, family_key, role)
               VALUES (?, ?, ?, ?)""",
            (experiment_id, protocol_cell_id, cell["family_key"], cell["role"]),
        )
    except sqlite3.IntegrityError as exc:
        raise PlanError(f"failed to link experiment {experiment_id}: {exc}") from exc
    row = conn.execute(
        "SELECT * FROM research_experiment_protocol_links WHERE experiment_id = ?",
        (experiment_id,),
    ).fetchone()
    return row_to_dict(row)


def link_experiment_to_cell(
    db,
    *,
    experiment_id: str,
    protocol_cell_id: str,
    conn=None,
) -> dict:
    """在一个写事务内重验并链接实验，且执行 charter 新实验预算门。

    传入 conn 时由调用方持有事务与提交边界，可读取该事务里尚未提交的
    实验；未传时本函数开启 BEGIN IMMEDIATE 并随连接上下文提交。复现
    （由实验行不可变的 is_reproduction 判定）不占新的 charter 实验预算。
    """
    if conn is not None:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        return _link_experiment_to_cell(
            conn,
            experiment_id=experiment_id,
            protocol_cell_id=protocol_cell_id,
        )
    with db.connect() as own:
        own.execute("BEGIN IMMEDIATE")
        return _link_experiment_to_cell(
            own,
            experiment_id=experiment_id,
            protocol_cell_id=protocol_cell_id,
        )
