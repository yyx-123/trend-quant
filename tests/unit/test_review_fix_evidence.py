"""EvidenceService 评审修复回归测试；全部数据均位于 tmp_path 隔离库。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys

import pytest

from data.storage.db import Database
from research import review
from research.evidence_service import EvidenceService

pytestmark = pytest.mark.unit

SESSION_ID = "S-EVIDENCE"
TOPIC_ID = "T-EVIDENCE"
PROTOCOL_ID = "BP-EVIDENCE"
CELL_ID = "C-EVIDENCE"
EXPERIMENT_ID = "E-DECLARED"
OTHER_EXPERIMENT_ID = "E-UNDECLARED"
RUN_A = "R-EVIDENCE-A"
RUN_B = "R-EVIDENCE-B"

EXPERIMENT_ARRAY_SECTIONS = (
    "warnings", "runs", "fills", "orders", "unfilled", "positions", "nav", "gate_log",
)
RUN_ARRAY_SECTIONS = (
    "fills", "orders", "unfilled", "positions", "nav", "gate_log",
)


def _seed_review_db(db: Database) -> None:
    """直接填充取证存储，不发起实验、不触碰生产库或 holdout。"""
    spec = json.dumps(
        {"window": ["2020-01-01", "2020-12-31"], "universe": ["AAA.SS"]},
        ensure_ascii=False,
    )
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO research_sessions(session_id,kind,label) VALUES (?,?,?)",
            (SESSION_ID, "ai", "evidence-regression"),
        )
        conn.execute(
            """INSERT INTO research_topics
               (id,title,question,owner_session,created_by)
               VALUES (?,?,?,?,?)""",
            (TOPIC_ID, "证据回归", "隔离证据是否完整且只读", SESSION_ID, "ai"),
        )
        conn.execute(
            """INSERT INTO research_charters
               (id,topic_id,version,claim_scope,objective_json,axes_json,
                budget_json,stop_rules_json,created_by)
               VALUES (?,?,1,?,?,?,?,?,?)""",
            (
                "CH-EVIDENCE", TOPIC_ID, "bounded",
                json.dumps({"primary": "证据回归"}), "{}",
                json.dumps({"max_experiments": 2}), "{}", SESSION_ID,
            ),
        )
        conn.execute(
            """INSERT INTO research_batch_protocols
               (id,charter_id,version,planned_trials,created_by)
               VALUES (?,?,1,1,?)""",
            (PROTOCOL_ID, "CH-EVIDENCE", SESSION_ID),
        )
        conn.execute(
            """INSERT INTO research_protocol_cells
               (id,protocol_id,family_key,role,evaluation_module,hypothesis,
                planned_spec_json,required,expected_information)
               VALUES (?,?,?,?,?,?,?,1,?)""",
            (
                CELL_ID, PROTOCOL_ID, "evidence", "anchor", "portfolio_backtest@1",
                "验证隔离证据读取", spec, "完整证据",
            ),
        )
        for experiment_id in (EXPERIMENT_ID, OTHER_EXPERIMENT_ID):
            conn.execute(
                """INSERT INTO research_experiments
                   (id,title,owner_session,created_by,topic_id,evaluation_module,
                    subject_key,spec_json,hypothesis,status,attempt_index)
                   VALUES (?,?,?,?,?,?,?,?,?,?,1)""",
                (
                    experiment_id, f"证据 {experiment_id}", SESSION_ID, "ai", TOPIC_ID,
                    "portfolio_backtest@1", f"subject-{experiment_id}", spec,
                    "仅构造隔离取证数据", "verdicted",
                ),
            )
            warnings = [f"{experiment_id}-warning-{index}" for index in range(5)]
            conn.execute(
                """INSERT INTO research_verdicts
                   (id,experiment_id,baseline_json,evidence_json,warnings_json,
                    report_json,suggested_verdict,final_verdict,reasoning,confirmed_by)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    f"V-{experiment_id}", experiment_id, "{}",
                    json.dumps({"performance_grade": "potential"}),
                    json.dumps(warnings), json.dumps({"resolved_config_yaml": "test: true"}),
                    "inconclusive", "inconclusive", "隔离测试判定", SESSION_ID,
                ),
            )
        conn.execute(
            """INSERT INTO research_experiment_protocol_links
               (experiment_id,protocol_cell_id,family_key,role)
               VALUES (?,?,?,?)""",
            (EXPERIMENT_ID, CELL_ID, "evidence", "anchor"),
        )

        for run_id in (RUN_A, RUN_B):
            conn.execute(
                "INSERT INTO engine_runs(run_id,kind,status) VALUES (?,?,?)",
                (run_id, "backtest", "finished"),
            )
            conn.execute(
                """INSERT INTO research_runs
                   (id,experiment_id,engine_run_id,window_start,window_end,
                    window_kind,holdout_touched)
                   VALUES (?,?,?,?,?,?,0)""",
                (f"RR-{run_id}", EXPERIMENT_ID, run_id, "2020-01-01", "2020-12-31", "sample"),
            )
            for index in range(5):
                day = f"2020-01-{index + 2:02d}"
                order_id = f"{run_id}-order-{index}"
                conn.execute(
                    """INSERT INTO engine_orders
                       (run_id,order_id,decision_date,target_fill_date,symbol,side,
                        intent_type,intent_value,status)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (run_id, order_id, day, day, "AAA.SS", "buy", "quantity", 100 + index, "filled"),
                )
                conn.execute(
                    """INSERT INTO engine_fills
                       (run_id,order_id,symbol,fill_date,base_price,fill_price,quantity)
                       VALUES (?,?,?,?,?,?,?)""",
                    (run_id, order_id, "AAA.SS", day, 10 + index, 10 + index, 100),
                )
                conn.execute(
                    """INSERT INTO engine_unfilled
                       (run_id,order_id,symbol,decision_date,reason,intent_snapshot_json)
                       VALUES (?,?,?,?,?,?)""",
                    (run_id, f"{run_id}-unfilled-{index}", "AAA.SS", day, "limit_up", "{}"),
                )
                conn.execute(
                    """INSERT INTO engine_positions
                       (run_id,date,symbol,quantity,sellable_quantity,avg_cost,entry_price)
                       VALUES (?,?,?,?,?,?,?)""",
                    (run_id, day, "AAA.SS", 100 + index, 100 + index, 10, 10),
                )
                conn.execute(
                    """INSERT INTO engine_daily_nav
                       (run_id,date,cash,positions_value,equity,heat,exposure)
                       VALUES (?,?,?,?,?,?,?)""",
                    (run_id, day, 1000, 1000 + index, 2000 + index, 0.1, 0.5),
                )
                conn.execute(
                    """INSERT INTO engine_gate_log
                       (run_id,date,gate,symbol,reason,payload_json)
                       VALUES (?,?,?,?,?,?)""",
                    (
                        run_id, day, "heat_cap", "AAA.SS", f"reason-{index}",
                        json.dumps({"run_id": run_id, "sequence": index}, sort_keys=True),
                    ),
                )


@pytest.fixture(scope="module")
def evidence_db(tmp_path_factory) -> Database:
    path = tmp_path_factory.mktemp("evidence-pages") / "research.db"
    db = Database(path, schema_profile="research")
    _seed_review_db(db)
    return db


def _read_all_pages(service: EvidenceService, *, section: str, experiment_id=None, run_id=None):
    def fetch(cursor, limit):
        if run_id is not None:
            return service.get_run_evidence(run_id, section, cursor=cursor, limit=limit)
        return service.get_experiment_evidence(
            experiment_id, section, cursor=cursor, limit=limit,
        )

    limit = 1 if run_id is None and section == "runs" else 2
    pages = []
    cursor = None
    for _ in range(20):
        page = fetch(cursor, limit)
        pages.append(page)
        assert service.verify_receipt(page["receipt"]) is True
        cursor = page["next_cursor"]
        if cursor is None:
            break
    else:
        pytest.fail(f"pagination did not terminate for {experiment_id or run_id}/{section}")

    full = fetch(None, 1000)
    joined = [item for page in pages for item in page["content"]]
    assert len(pages) >= 2, f"expected multiple pages for {experiment_id or run_id}/{section}"
    assert joined == full["content"]
    assert len({page["source_evidence_hash"] for page in pages}) == 1
    return joined, pages


def test_same_content_has_different_hashes_across_projection_versions(evidence_db, monkeypatch):
    import research.evidence_service as evidence_module

    service = EvidenceService(evidence_db)
    monkeypatch.setattr(evidence_module, "PROJECTION_VERSION", "research_evidence.test.v1")
    first = service.get_experiment_evidence(EXPERIMENT_ID, "warnings", limit=2)
    monkeypatch.setattr(evidence_module, "PROJECTION_VERSION", "research_evidence.test.v2")
    second = service.get_experiment_evidence(EXPERIMENT_ID, "warnings", limit=2)

    assert first["content"] == second["content"]
    keys = ("source_evidence_hash", "returned_content_hash", "request_hash")
    first_hashes = {key: first[key] for key in keys[:2]}
    second_hashes = {key: second[key] for key in keys[:2]}
    first_hashes["request_hash"] = first["receipt"]["request_hash"]
    second_hashes["request_hash"] = second["receipt"]["request_hash"]
    differences = {key: first_hashes[key] != second_hashes[key] for key in keys}
    assert differences == dict.fromkeys(keys, True)


@pytest.mark.parametrize(
    ("scope", "section"),
    [("experiment", section) for section in EXPERIMENT_ARRAY_SECTIONS]
    + [("run", section) for section in RUN_ARRAY_SECTIONS],
)
def test_every_array_section_reassembles_across_pages(evidence_db, scope, section):
    service = EvidenceService(evidence_db)
    kwargs = (
        {"run_id": RUN_A} if scope == "run" else {"experiment_id": EXPERIMENT_ID}
    )
    _read_all_pages(service, section=section, **kwargs)


def test_real_run_gate_log_is_filtered_by_run_and_paginated(evidence_db):
    service = EvidenceService(evidence_db)
    run_rows, run_pages = _read_all_pages(service, run_id=RUN_A, section="gate_log")
    assert len(run_pages) == 3
    assert len(run_rows) == 5
    assert {row["run_id"] for row in run_rows} == {RUN_A}

    experiment_rows, _ = _read_all_pages(
        service, experiment_id=EXPERIMENT_ID, section="gate_log",
    )
    assert len(experiment_rows) == 10
    assert {row["run_id"] for row in experiment_rows} == {RUN_A, RUN_B}


def _resign(service: EvidenceService, receipt: dict) -> dict:
    """保留有效签名以单独验证 hash/locator 防线，而非提前停在签名检查。"""
    forged = dict(receipt)
    forged.pop("signature", None)
    forged["signature"] = service._sign(forged)
    return forged


def _assert_rejected_without_access(db, *, label, receipt, match):
    assessment = {
        "covered_cell_ids": [CELL_ID],
        "missing_critical_cell_ids": [],
        "alternative_explanations": ["伪造回执不应成为评审证据"],
        "next_action": {"kind": "refine_cell", "cell_ids": [CELL_ID]},
        "claim_limit": "仅当前隔离测试",
        "holdout_requested": False,
    }
    try:
        review.record_review(
            db, session_id=SESSION_ID, topic_id=TOPIC_ID, protocol_id=PROTOCOL_ID,
            input_experiment_ids=[EXPERIMENT_ID], reviewer_model="test-reviewer",
            skill_git_hash="test", assessment=assessment, input_hash="test-input",
            evidence_receipts=[receipt],
        )
    except ValueError as exc:
        assert match in str(exc), f"{label}: unexpected rejection: {exc}"
    else:
        pytest.fail(f"{label}: forged receipt was accepted")

    with db.connect() as conn:
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "research_reviews", "research_review_inputs", "research_evidence_access",
            )
        }
    assert counts == dict.fromkeys(counts, 0), label


def test_forgeries_are_rejected_without_evidence_access_writes(tmp_path):
    db = Database(tmp_path / "review-forgery.db", schema_profile="research")
    _seed_review_db(db)
    service = EvidenceService(db)
    declared = service.get_experiment_evidence(EXPERIMENT_ID, "warnings", limit=2)["receipt"]
    undeclared = service.get_experiment_evidence(
        OTHER_EXPERIMENT_ID, "warnings", limit=2,
    )["receipt"]
    run_receipt = service.get_run_evidence(RUN_A, "fills", limit=2)["receipt"]

    cases = [
        ("real but undeclared experiment", undeclared, "declared"),
        (
            "stale projection",
            dict(declared, projection_version="research_evidence.stale.v0"),
            "projection",
        ),
        (
            "request hash mismatch",
            _resign(service, dict(run_receipt, request_hash="0" * 64)),
            "hash/locator mismatch",
        ),
        (
            "source hash mismatch",
            _resign(service, dict(run_receipt, source_evidence_hash="0" * 64)),
            "hash/locator mismatch",
        ),
        (
            "cursor mismatch",
            _resign(service, dict(run_receipt, cursor="2")),
            "hash/locator mismatch",
        ),
        (
            "limit mismatch",
            _resign(service, dict(run_receipt, limit=3)),
            "hash/locator mismatch",
        ),
        (
            "run mismatch",
            _resign(service, dict(run_receipt, run_id=RUN_B)),
            "hash/locator mismatch",
        ),
    ]
    for label, receipt, match in cases:
        _assert_rejected_without_access(db, label=label, receipt=receipt, match=match)


def _journal_mode_delete(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        mode = connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        assert str(mode).lower() == "delete"
    finally:
        connection.close()


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_evidence_query_supports_os_readonly_file_when_enforceable(tmp_path):
    path = tmp_path / "os-readonly.db"
    db = Database(path, schema_profile="research")
    _seed_review_db(db)
    from research.evidence_service import ensure_evidence_signing_key

    ensure_evidence_signing_key(db)  # 可写 bootstrap；只读查询不再初始化
    _journal_mode_delete(path)
    before = _file_hash(path)
    original_mode = stat.S_IMODE(path.stat().st_mode)

    try:
        path.chmod(original_mode & ~0o222)
        if os.name == "nt":
            enforceable = bool(
                path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
            )
        else:
            enforceable = not os.access(path, os.W_OK)
        if not enforceable:
            pytest.skip("当前平台/权限无法可靠设置 OS 只读文件")

        readonly = Database(path, schema_profile="research", readonly=True)
        page = EvidenceService(readonly).get_run_evidence(RUN_A, "gate_log", limit=2)
        assert len(page["content"]) == 2
        assert {row["run_id"] for row in page["content"]} == {RUN_A}
        assert _file_hash(path) == before
    finally:
        path.chmod(original_mode)


def test_every_readonly_cli_command_leaves_databases_and_topics_unchanged(tmp_path):
    from scripts.research_cli import READ_ONLY_COMMANDS

    research_path = tmp_path / "cli-research.db"
    market_path = tmp_path / "cli-market.db"
    topics_dir = tmp_path / "topics-must-not-be-created"
    db = Database(research_path, schema_profile="research")
    _seed_review_db(db)
    Database(market_path, schema_profile="market_snapshot")
    _journal_mode_delete(research_path)
    _journal_mode_delete(market_path)

    root = Path(__file__).resolve().parents[2]
    base = [
        sys.executable, str(root / "scripts" / "research_cli.py"),
        "--db", str(research_path), "--market-db", str(market_path),
        "--topics-dir", str(topics_dir),
    ]
    arguments = {
        "status": [EXPERIMENT_ID],
        "get-experiment": [EXPERIMENT_ID],
        "coverage": ["--topic", TOPIC_ID],
        "review-input": ["--topic", TOPIC_ID, "--protocol", PROTOCOL_ID],
    }
    before = (_file_hash(research_path), _file_hash(market_path))
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")

    for command in sorted(READ_ONLY_COMMANDS):
        result = subprocess.run(
            [*base, command, *arguments.get(command, [])],
            cwd=root, env=env, capture_output=True, text=True,
            encoding="utf-8", timeout=60,
        )
        assert result.returncode == 0, (
            f"{command} failed\nstdout={result.stdout}\nstderr={result.stderr}"
        )
        after = (_file_hash(research_path), _file_hash(market_path))
        assert after == before, f"{command} changed a database"
        assert not topics_dir.exists(), f"{command} created the topics directory"
