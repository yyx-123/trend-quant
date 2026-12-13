"""覆盖投影的 tmp-path SQLite 集成测试；不连接生产库。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from data.storage.db import Database
from research.coverage import bounded_coverage_ok, build_topic_coverage

pytestmark = pytest.mark.integration

TOPIC_ID = "T001"
SESSION_ID = "coverage-test-human"


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "coverage.db")


@pytest.fixture
def topic_id(db: Database) -> str:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO research_sessions (session_id, kind) VALUES (?, 'human')",
            (SESSION_ID,),
        )
        conn.execute(
            """INSERT INTO research_topics
               (id, title, question, owner_session, created_by)
               VALUES (?, '覆盖测试', '执行与证据是否分离', ?, 'human')""",
            (TOPIC_ID, SESSION_ID),
        )
    return TOPIC_ID


def _insert_experiment(
    db: Database,
    experiment_id: str,
    *,
    status: str = "verdicted",
    reproduction: int = 0,
    parent: str | None = None,
    spec: dict | None = None,
) -> None:
    spec = spec or {
        "base": "base-v1@1",
        "diff": [{"slot": "signal", "from": "a@1", "to": "b@1"}],
        "window": ["2020-01-01", "2024-12-31"],
    }
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_experiments
               (id, title, owner_session, created_by, topic_id, evaluation_module,
                subject_key, spec_json, hypothesis, parent_experiment_id,
                status, attempt_index, is_reproduction)
               VALUES (?, ?, ?, 'human', ?, 'portfolio_backtest@1', ?,
                       ?, '覆盖投影集成测试假设', ?, ?, 1, ?)""",
            (
                experiment_id,
                experiment_id,
                SESSION_ID,
                TOPIC_ID,
                experiment_id,
                json.dumps(spec),
                parent,
                status,
                reproduction,
            ),
        )


def _insert_verdict(
    db: Database,
    verdict_id: str,
    experiment_id: str,
    final: str,
    *,
    supersedes: str | None = None,
) -> None:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_verdicts
               (id, experiment_id, baseline_json, evidence_json, warnings_json,
                report_json, suggested_verdict, final_verdict, reasoning, supersedes)
               VALUES (?, ?, '{}', '{"source": "test"}', '[]', '{}', ?, ?,
                       '覆盖测试定论', ?)""",
            (verdict_id, experiment_id, final, final, supersedes),
        )


def _insert_run(db: Database, run_id: str, experiment_id: str) -> None:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_runs
               (id, experiment_id, window_start, window_end, window_kind)
               VALUES (?, ?, '2020-01-01', '2024-12-31', 'sample')""",
            (run_id, experiment_id),
        )


def _add_plan(db: Database, cells: list[dict]) -> None:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_charters
               (id, topic_id, version, claim_scope, objective_json, axes_json,
                budget_json, stop_rules_json, created_by)
               VALUES ('CH001', ?, 1, 'bounded', '{}', '{}', '{}', '{}', ?)""",
            (TOPIC_ID, SESSION_ID),
        )
        conn.execute(
            """INSERT INTO research_batch_protocols
               (id, charter_id, version, planned_trials, created_by)
               VALUES ('P001', 'CH001', 1, ?, ?)""",
            (len(cells), SESSION_ID),
        )
        for cell in cells:
            conn.execute(
                """INSERT INTO research_protocol_cells
                   (id, protocol_id, family_key, role, evaluation_module, hypothesis,
                    dimensions_json, planned_spec_json, required, condition_text,
                    expected_information, skip_reason)
                   VALUES (?, 'P001', ?, ?, 'portfolio_backtest@1', '计划格假设',
                           ?, ?, ?, '', '覆盖所需信息', ?)""",
                (
                    cell["id"],
                    cell.get("family_key", "family"),
                    cell.get("role", "anchor"),
                    json.dumps(cell.get("dimensions", {})),
                    json.dumps(cell.get("planned_spec", {"base": "base-v1@1"})),
                    cell.get("required", 1),
                    cell.get("skip_reason", ""),
                ),
            )


def _link(
    db: Database,
    experiment_id: str,
    cell_id: str,
    *,
    family_key: str = "family",
    role: str = "anchor",
) -> None:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_experiment_protocol_links
               (experiment_id, protocol_cell_id, family_key, role)
               VALUES (?, ?, ?, ?)""",
            (experiment_id, cell_id, family_key, role),
        )


def _by_id(rows: list[dict]) -> dict[str, dict]:
    return {row["id"] if "id" in row else row["experiment_id"]: row for row in rows}


def test_topic_coverage_separates_execution_evidence_and_reproduction(
    db: Database, topic_id: str
) -> None:
    _add_plan(db, [
        {"id": "C-R", "role": "anchor", "dimensions": {"axis": "anchor"}},
        {"id": "C-I", "role": "horizontal"},
        {"id": "C-F", "role": "vertical"},
        {"id": "C-X", "role": "challenge"},
        {"id": "C-REPRO", "role": "confirm"},
        {"id": "C-SKIP", "role": "holdout", "skip_reason": "未经授权不触碰"},
        {"id": "C-OPTIONAL", "role": "smoke", "required": 0},
    ])
    cases = [
        ("E-R", "verdicted", "rejected", "C-R", 0),
        ("E-I", "verdicted", "inconclusive", "C-I", 0),
        ("E-F", "failed", None, "C-F", 0),
        ("E-X", "rejected_intake", None, "C-X", 0),
        ("E-BASE", "verdicted", "confirmed", "C-REPRO", 0),
        ("E-REPRO", "verdicted", "confirmed", "C-REPRO", 1),
    ]
    for index, (exp_id, status, final, cell_id, reproduction) in enumerate(cases):
        _insert_experiment(
            db,
            exp_id,
            status=status,
            reproduction=reproduction,
            parent="E-BASE" if reproduction else None,
        )
        if final is not None:
            _insert_verdict(db, f"V{index:05d}", exp_id, final)
        _insert_run(db, f"R{index:05d}", exp_id)
        _link(db, exp_id, cell_id)

    coverage = build_topic_coverage(db, topic_id)
    experiments = _by_id(coverage["experiments"])
    cells = _by_id(coverage["planned_cells"])

    assert experiments["E-R"]["execution_coverage"] == "completed"
    assert experiments["E-R"]["evidence_verdict"] == "rejected"
    assert experiments["E-R"]["evidence_sufficient"] is True
    assert experiments["E-I"]["execution_coverage"] == "completed"
    assert experiments["E-I"]["evidence_sufficient"] is False
    assert experiments["E-F"]["execution_coverage"] == "failed"
    assert experiments["E-X"]["execution_coverage"] == "rejected_intake"
    assert experiments["E-REPRO"]["new_coverage"] is False
    assert experiments["E-R"]["actual_runs"][0]["id"] == "R00000"
    assert experiments["E-R"]["verdict"]["evidence"] == {"source": "test"}

    assert cells["C-R"]["covered"] is True
    assert cells["C-I"]["covered"] is True
    assert cells["C-F"]["covered"] is False
    assert cells["C-X"]["covered"] is False
    assert cells["C-SKIP"]["requirement_met"] is True
    assert cells["C-REPRO"]["experiment_ids"] == ["E-BASE", "E-REPRO"]
    assert cells["C-REPRO"]["execution_coverage"]["completed"] == 1
    assert cells["C-REPRO"]["evidence_verdict"]["confirmed"] == 1
    assert cells["C-R"]["dimensions"] == {"axis": "anchor"}
    assert cells["C-R"]["planned_spec"] == {"base": "base-v1@1"}

    summary = coverage["summary"]
    assert summary["planned"] is True
    assert summary["n_experiments"] == 6
    assert summary["n_coverage_experiments"] == 5
    assert summary["n_reproductions"] == 1
    assert summary["execution_coverage"] == {
        "completed": 3,
        "pending": 0,
        "failed": 1,
        "rejected_intake": 1,
    }
    assert summary["evidence_verdict"] == {
        "confirmed": 1,
        "rejected": 1,
        "inconclusive": 1,
        "none": 2,
    }
    assert summary["required_cells"] == {
        "total": 6,
        "covered": 3,
        "skipped": 1,
        "open": 2,
    }
    assert summary["bounded_coverage_ok"] is False
    assert bounded_coverage_ok(coverage) is False


def test_bounded_coverage_allows_rejected_inconclusive_and_explicit_skip(
    db: Database, topic_id: str
) -> None:
    _add_plan(db, [
        {"id": "C-R"},
        {"id": "C-I", "role": "horizontal"},
        {"id": "C-SKIP", "role": "holdout", "skip_reason": "信息不可得"},
        {"id": "C-OPTIONAL", "role": "smoke", "required": 0},
    ])
    for exp_id, cell_id, final in (
        ("E-R", "C-R", "rejected"),
        ("E-I", "C-I", "inconclusive"),
    ):
        _insert_experiment(db, exp_id)
        _insert_verdict(db, f"V-{exp_id}", exp_id, final)
        _link(db, exp_id, cell_id)

    coverage = build_topic_coverage(db, topic_id)
    assert bounded_coverage_ok(coverage) is True
    assert coverage["summary"]["bounded_coverage_ok"] is True
    assert coverage["summary"]["required_cells"] == {
        "total": 3,
        "covered": 2,
        "skipped": 1,
        "open": 0,
    }
    assert coverage["summary"]["evidence_sufficiency"] == {
        "sufficient": 1,
        "insufficient": 1,
        "unavailable": 0,
    }


def test_legacy_topic_returns_unplanned_footprint_and_canonical_verdict(
    db: Database, topic_id: str
) -> None:
    _insert_experiment(db, "E-OLD")
    _insert_verdict(db, "V00001", "E-OLD", "rejected")
    # 复核稿 id 更新，但不得劫持原生定论。
    _insert_verdict(
        db, "V00002", "E-OLD", "confirmed", supersedes="E-OLD"
    )
    _insert_run(db, "R-OLD", "E-OLD")

    coverage = build_topic_coverage(db, topic_id)
    assert coverage["planned_cells"] == []
    assert coverage["summary"]["planned"] is False
    assert coverage["summary"]["n_unplanned_experiments"] == 1
    assert coverage["summary"]["bounded_coverage_ok"] is True

    footprint = coverage["experiments"][0]
    assert footprint["role"] == "unplanned"
    assert footprint["protocol_cell_id"] is None
    assert footprint["family_key"] is None
    assert footprint["universe"] == "unresolved_base"
    assert footprint["actual_runs"][0]["id"] == "R-OLD"
    assert footprint["verdict"]["id"] == "V00001"
    assert footprint["evidence_verdict"] == "rejected"
