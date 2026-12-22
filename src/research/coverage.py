"""只读的课题覆盖投影：计划格、实验足迹与证据判定分层。

本模块只执行 SELECT，不创建表、不改状态，也不解析策略库。特别是
portfolio_backtest 的 universe 只来自显式 diff；其余情况标为
'unresolved_base'，避免把未展开的 base 配置冒充成已解析股票池。
"""

from __future__ import annotations

from collections import Counter
import json
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from research.ledger import loads, rows_to_dicts
from research.verdict import canonical_verdict

if TYPE_CHECKING:
    from data.storage.db import Database


Row = Mapping[str, Any]
Projection = dict[str, Any]

__all__ = ["bounded_coverage_ok", "build_topic_coverage", "experiment_footprint"]


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


def _experiment_spec(exp: Row) -> dict[str, Any]:
    spec = exp.get("spec")
    if isinstance(spec, Mapping):
        return dict(spec)
    decoded = loads(exp.get("spec_json"), {})
    return dict(decoded) if isinstance(decoded, Mapping) else {}


def _decode_verdict(verdict: Row | None) -> dict[str, Any] | None:
    if verdict is None:
        return None
    row = dict(verdict)
    for source, target, default in (
        ("baseline_json", "baseline", {}),
        ("evidence_json", "evidence", {}),
        ("warnings_json", "warnings", []),
        ("report_json", "report", {}),
    ):
        if source in row:
            row[target] = loads(row[source], default)
        else:
            row.setdefault(target, default)
    return row


def _backtest_universe(spec: Mapping[str, Any]) -> Any:
    """只投影 universe diff；没有该 diff 时不猜测 base 内的 universe。"""
    diff = spec.get("diff")
    if isinstance(diff, Mapping):
        changes: Iterable[Any] = (diff,)
    elif isinstance(diff, (list, tuple)):
        changes = diff
    else:
        changes = ()
    for change in changes:
        if isinstance(change, Mapping) and change.get("slot") == "universe":
            return dict(change)
    return "unresolved_base"


def _execution_coverage(status: str) -> str:
    if status == "verdicted":
        return "completed"
    if status in {"failed", "rejected_intake"}:
        return status
    return "pending"


def experiment_footprint(
    exp: Row,
    *,
    runs: Iterable[Row] | None = None,
    link: Row | None = None,
    verdict: Row | None = None,
) -> Projection:
    """从既有实验行构造无副作用足迹。

    execution_coverage 只回答执行是否完成；evidence_verdict 则保留
    confirmed / rejected / inconclusive 的证据语义。rejected 与 inconclusive
    都是 completed，但 inconclusive 的 evidence_sufficient 为 False。

    new_coverage 仅在非复现且状态为 verdicted 时为真。复现仍有真实执行
    足迹，但不会增加新的课题覆盖。
    """
    spec = _experiment_spec(exp)
    status = str(exp.get("status") or "")
    module = str(exp.get("evaluation_module") or "")
    link_row = dict(link or {})
    verdict_row = _decode_verdict(verdict)
    evidence_verdict = (verdict_row or {}).get("final_verdict")
    is_reproduction = _as_bool(exp.get("is_reproduction"))

    if module.split("@", 1)[0] == "portfolio_backtest":
        universe = _backtest_universe(spec)
    else:
        universe = spec.get("universe")

    if evidence_verdict in {"confirmed", "rejected"}:
        evidence_sufficient: bool | None = True
    elif evidence_verdict == "inconclusive":
        evidence_sufficient = False
    else:
        evidence_sufficient = None

    return {
        "experiment_id": exp.get("id"),
        "topic_id": exp.get("topic_id"),
        "evaluation_module": exp.get("evaluation_module"),
        "status": status,
        "window": spec.get("window"),
        "base": spec.get("base"),
        "diff": spec.get("diff"),
        "universe": universe,
        "parent_experiment_id": exp.get("parent_experiment_id"),
        "protocol_cell_id": link_row.get("protocol_cell_id"),
        "family_key": link_row.get("family_key"),
        "role": str(link_row.get("role") or "unplanned"),
        "actual_runs": [dict(run) for run in (runs or ())],
        "verdict": verdict_row,
        "execution_coverage": _execution_coverage(status),
        "evidence_verdict": evidence_verdict,
        "evidence_sufficient": evidence_sufficient,
        "is_reproduction": is_reproduction,
        "new_coverage": status == "verdicted" and not is_reproduction,
    }


def _execution_summary(experiments: Iterable[Row]) -> dict[str, int]:
    counts: Counter[str] = Counter(
        str(exp.get("execution_coverage") or "pending") for exp in experiments
    )
    return {
        key: counts.get(key, 0)
        for key in ("completed", "pending", "failed", "rejected_intake")
    }


def _verdict_summary(experiments: Iterable[Row]) -> dict[str, int]:
    counts: Counter[str] = Counter(
        str(exp.get("evidence_verdict") or "none") for exp in experiments
    )
    return {
        key: counts.get(key, 0)
        for key in ("confirmed", "rejected", "inconclusive", "none")
    }


def build_topic_coverage(db: Database, topic_id: str, projection: str = "full") -> Projection:
    """从 SQLite 台账只读重建课题覆盖。

    planned_cells 通过 charter -> protocol -> cell 归属课题，因而没有实验的
    required cell 也不会消失。新增链接/计划表不存在时按旧课题处理；实验、
    run 与 canonical verdict 仍可形成 unplanned 足迹。
    """
    with db.connect() as conn:
        table_rows = conn.execute(
            """SELECT name FROM sqlite_master
               WHERE type = 'table' AND name IN (
                   'research_runs', 'research_verdicts', 'research_charters',
                   'research_batch_protocols', 'research_protocol_cells',
                   'research_experiment_protocol_links'
               )"""
        ).fetchall()
        tables = {row["name"] for row in table_rows}

        exp_rows = rows_to_dicts(
            conn.execute(
                "SELECT * FROM research_experiments WHERE topic_id = ? ORDER BY id",
                (topic_id,),
            ).fetchall()
        )

        run_rows: list[dict[str, Any]] = []
        if "research_runs" in tables:
            run_rows = rows_to_dicts(
                conn.execute(
                    """SELECT r.* FROM research_runs r
                       JOIN research_experiments e ON e.id = r.experiment_id
                       WHERE e.topic_id = ? ORDER BY r.experiment_id, r.id""",
                    (topic_id,),
                ).fetchall()
            )

        verdict_rows: list[dict[str, Any]] = []
        if "research_verdicts" in tables:
            verdict_rows = rows_to_dicts(
                conn.execute(
                    """SELECT v.* FROM research_verdicts v
                       JOIN research_experiments e ON e.id = v.experiment_id
                       WHERE e.topic_id = ? ORDER BY v.experiment_id, v.id""",
                    (topic_id,),
                ).fetchall()
            ) if projection == "full" else rows_to_dicts(
                conn.execute(
                    """SELECT v.id,v.experiment_id,v.generated_at,
                              json_extract(v.evidence_json,'$.performance_grade') AS performance_grade,
                              json_extract(v.evidence_json,'$.experiment_summary') AS experiment_summary,
                              json_extract(v.evidence_json,'$.actual_positions') AS actual_positions,
                              json_extract(v.evidence_json,'$.average_exposure') AS average_exposure,
                              v.warnings_json,v.suggested_verdict,v.final_verdict,
                              v.reasoning,v.confirmed_by,v.confirmed_at,
                              v.holdout_touched,v.attempt_index_snapshot,v.supersedes
                       FROM research_verdicts v
                       JOIN research_experiments e ON e.id=v.experiment_id
                       WHERE e.topic_id=? ORDER BY v.experiment_id,v.id""",
                    (topic_id,),
                ).fetchall()
            )
        if projection == "summary":
            for row in verdict_rows:
                summary = {}
                for key in ("performance_grade", "experiment_summary", "actual_positions", "average_exposure"):
                    value = row.pop(key, None)
                    if isinstance(value, str):
                        try:
                            value = json.loads(value)
                        except json.JSONDecodeError:
                            pass
                    if value is not None:
                        summary[key] = value
                row["evidence_json"] = json.dumps(summary, ensure_ascii=False)

        link_rows: list[dict[str, Any]] = []
        if "research_experiment_protocol_links" in tables:
            link_rows = rows_to_dicts(
                conn.execute(
                    """SELECT l.* FROM research_experiment_protocol_links l
                       JOIN research_experiments e ON e.id = l.experiment_id
                       WHERE e.topic_id = ? ORDER BY l.experiment_id""",
                    (topic_id,),
                ).fetchall()
            )

        has_plan = False
        if "research_charters" in tables:
            has_plan = conn.execute(
                "SELECT 1 FROM research_charters WHERE topic_id = ? LIMIT 1",
                (topic_id,),
            ).fetchone() is not None

        cell_rows: list[dict[str, Any]] = []
        charter_rows: list[dict[str, Any]] = []
        protocol_rows: list[dict[str, Any]] = []
        plan_tables = {
            "research_charters",
            "research_batch_protocols",
            "research_protocol_cells",
        }
        if plan_tables <= tables:
            charter_rows = rows_to_dicts(
                conn.execute(
                    "SELECT id, supersedes FROM research_charters WHERE topic_id = ?",
                    (topic_id,),
                ).fetchall()
            )
            protocol_rows = rows_to_dicts(
                conn.execute(
                    """SELECT p.id, p.charter_id, p.supersedes
                       FROM research_batch_protocols p
                       JOIN research_charters c ON c.id = p.charter_id
                       WHERE c.topic_id = ?""",
                    (topic_id,),
                ).fetchall()
            )
            cell_rows = rows_to_dicts(
                conn.execute(
                    """SELECT c.*, p.charter_id,
                              p.version AS protocol_version,
                              p.supersedes AS protocol_supersedes,
                              ch.version AS charter_version,
                              ch.supersedes AS charter_supersedes,
                              ch.claim_scope
                       FROM research_protocol_cells c
                       JOIN research_batch_protocols p ON p.id = c.protocol_id
                       JOIN research_charters ch ON ch.id = p.charter_id
                       WHERE ch.topic_id = ? ORDER BY c.id""",
                    (topic_id,),
                ).fetchall()
            )

    runs_by_exp: dict[str, list[dict[str, Any]]] = {}
    for run in run_rows:
        runs_by_exp.setdefault(str(run["experiment_id"]), []).append(run)

    verdicts_by_exp: dict[str, list[dict[str, Any]]] = {}
    for row in verdict_rows:
        decoded = _decode_verdict(row)
        if decoded is not None:
            verdicts_by_exp.setdefault(str(row["experiment_id"]), []).append(decoded)

    links_by_exp = {str(row["experiment_id"]): row for row in link_rows}

    experiments = [
        experiment_footprint(
            exp,
            runs=runs_by_exp.get(str(exp["id"]), ()),
            link=links_by_exp.get(str(exp["id"])),
            verdict=canonical_verdict(verdicts_by_exp.get(str(exp["id"]), [])),
        )
        for exp in exp_rows
    ]

    superseded_charters = {
        str(row["supersedes"]) for row in charter_rows if row.get("supersedes")
    }
    active_charter_ids = {
        str(row["id"]) for row in charter_rows if str(row["id"]) not in superseded_charters
    }
    superseded_protocols = {
        str(row["supersedes"]) for row in protocol_rows if row.get("supersedes")
    }
    active_protocol_ids = {
        str(row["id"])
        for row in protocol_rows
        if str(row["charter_id"]) in active_charter_ids
        and str(row["id"]) not in superseded_protocols
    }

    planned_cells: list[Projection] = []
    for raw_cell in cell_rows:
        cell = dict(raw_cell)
        cell["active"] = (
            str(cell["charter_id"]) in active_charter_ids
            and str(cell["protocol_id"]) in active_protocol_ids
        )
        cell["superseded"] = not cell["active"]
        cell["required"] = _as_bool(cell.get("required"))
        cell["dimensions"] = loads(cell.get("dimensions_json"), {})
        cell["planned_spec"] = loads(cell.get("planned_spec_json"), {})
        linked = [
            exp for exp in experiments
            if exp.get("protocol_cell_id") == cell.get("id")
        ]
        non_reproductions = [exp for exp in linked if not exp["is_reproduction"]]
        cell["experiment_ids"] = [exp["experiment_id"] for exp in linked]
        cell["execution_coverage"] = _execution_summary(non_reproductions)
        cell["evidence_verdict"] = _verdict_summary(non_reproductions)
        cell["covered"] = any(exp["new_coverage"] for exp in linked)
        cell["skipped"] = bool(str(cell.get("skip_reason") or "").strip())
        cell["requirement_met"] = (
            cell["covered"] or cell["skipped"] if cell["required"] else None
        )
        planned_cells.append(cell)

    non_reproductions = [exp for exp in experiments if not exp["is_reproduction"]]
    required_cells = [
        cell for cell in planned_cells if cell["required"] and cell["active"]
    ]
    covered_required = sum(bool(cell["covered"]) for cell in required_cells)
    skipped_required = sum(
        not cell["covered"] and cell["skipped"] for cell in required_cells
    )
    open_required = sum(
        not cell["covered"] and not cell["skipped"] for cell in required_cells
    )
    sufficient = sum(exp["evidence_sufficient"] is True for exp in non_reproductions)
    insufficient = sum(exp["evidence_sufficient"] is False for exp in non_reproductions)

    result: Projection = {
        "topic_id": topic_id,
        "planned_cells": planned_cells,
        "experiments": experiments,
        "summary": {
            "planned": has_plan,
            "n_experiments": len(experiments),
            "n_coverage_experiments": len(non_reproductions),
            "n_reproductions": len(experiments) - len(non_reproductions),
            "n_unplanned_experiments": sum(
                exp["role"] == "unplanned" for exp in non_reproductions
            ),
            "n_planned_cells": len(planned_cells),
            "active_charter_ids": sorted(active_charter_ids),
            "active_protocol_ids": sorted(active_protocol_ids),
            "n_required_cells": len(required_cells),
            "execution_coverage": _execution_summary(non_reproductions),
            "evidence_verdict": _verdict_summary(non_reproductions),
            "evidence_sufficiency": {
                "sufficient": sufficient,
                "insufficient": insufficient,
                "unavailable": len(non_reproductions) - sufficient - insufficient,
            },
            "required_cells": {
                "total": len(required_cells),
                "covered": covered_required,
                "skipped": skipped_required,
                "open": open_required,
            },
        },
    }
    result["summary"]["bounded_coverage_ok"] = bounded_coverage_ok(result)
    if projection == "summary":
        for experiment in result["experiments"]:
            latest = experiment.get("verdict") or {}
            evidence = latest.get("evidence") or {}
            experiment["verdict"] = {
                "suggested_verdict": latest.get("suggested_verdict"),
                "final_verdict": latest.get("final_verdict"),
                "performance_grade": evidence.get("performance_grade", "unknown"),
                "experiment_summary": evidence.get("experiment_summary"),
                "actual_positions": evidence.get("actual_positions"),
                "warnings": list(latest.get("warnings") or [])[:20],
            }
            for key in ("diff", "base", "universe", "window"):
                experiment.pop(key, None)
        for cell in result["planned_cells"]:
            if cell.get("superseded"):
                cell.pop("planned_spec", None)
                cell.pop("dimensions", None)
                cell.pop("planned_spec_json", None)
                cell.pop("dimensions_json", None)
        result["projection_version"] = "coverage.summary.v1"
    elif projection != "full":
        raise ValueError(f"unknown coverage projection: {projection}")
    return result


def bounded_coverage_ok(coverage: Row) -> bool:
    """每个 required cell 必须有非复现 verdicted 实验或显式 skip_reason。

    rejected/inconclusive 只要已到 verdicted 就满足执行覆盖；证据强弱仍由
    evidence_verdict 单独呈现。可选 cell 与无 required cell 的旧课题不阻塞。
    """
    summary = coverage.get("summary", {})
    if isinstance(summary, Mapping) and summary.get("planned"):
        for exp in coverage.get("experiments", ()):
            if (
                isinstance(exp, Mapping)
                and exp.get("role") == "unplanned"
                and exp.get("status") != "rejected_intake"
                and not _as_bool(exp.get("is_reproduction"))
            ):
                return False

    experiments = {
        exp.get("experiment_id"): exp
        for exp in coverage.get("experiments", ())
        if isinstance(exp, Mapping)
    }
    for cell in coverage.get("planned_cells", ()):
        if not isinstance(cell, Mapping) or cell.get("active", True) is False:
            continue
        if not isinstance(cell, Mapping) or not _as_bool(cell.get("required")):
            continue
        if str(cell.get("skip_reason") or "").strip():
            continue
        covered = False
        for experiment_id in cell.get("experiment_ids", ()):
            exp = experiments.get(experiment_id)
            if (
                isinstance(exp, Mapping)
                and exp.get("status") == "verdicted"
                and not _as_bool(exp.get("is_reproduction"))
            ):
                covered = True
                break
        if not covered:
            return False
    return True
