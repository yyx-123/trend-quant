"""P1-A：渐进披露、只读证据分页回执与 CLI 零写副作用。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from data.storage.db import Database
from engine.store import EngineStore
from research import lifecycle, verdict

pytestmark = pytest.mark.unit


def _base_db(db):
    with db.connect() as conn:
        conn.execute("INSERT INTO research_sessions(session_id,kind) VALUES ('S1','ai')")
        conn.execute(
            """INSERT INTO research_topics(id,title,question,owner_session,created_by)
               VALUES ('T900','证据','只读证据完整吗','S1','ai')"""
        )
        conn.execute(
            """INSERT INTO research_experiments
               (id,title,owner_session,created_by,topic_id,evaluation_module,subject_key,
                spec_json,hypothesis,status,attempt_index)
               VALUES ('E9000','实验','S1','ai','T900','portfolio_backtest@1','X','{}',
                       '验证完整证据能够分节分页读取','queued',1)"""
        )
        conn.execute(
            "INSERT INTO engine_runs(run_id,kind,status) VALUES ('R9000','backtest','finished')"
        )
        conn.execute(
            "INSERT INTO research_runs(id,experiment_id,engine_run_id) VALUES ('RR9000','E9000','R9000')"
        )
        for i in range(5):
            oid = f"O{i}"
            conn.execute(
                """INSERT INTO engine_orders
                   (run_id,order_id,decision_date,target_fill_date,symbol,side,intent_type,intent_value)
                   VALUES ('R9000',?,'2023-01-02','2023-01-02','AAA.SS','buy','quantity',100)""",
                (oid,),
            )
            conn.execute(
                """INSERT INTO engine_fills
                   (run_id,order_id,symbol,fill_date,base_price,fill_price,quantity)
                   VALUES ('R9000',?,'AAA.SS','2023-01-02',10,10,100)""",
                (oid,),
            )
    lifecycle.transition(db, "E9000", "running")
    lifecycle.transition(db, "E9000", "evaluating")
    verdict.insert_platform_verdict(
        db, experiment_id="E9000", baseline={"kind": "test"},
        evidence={"performance_grade": "potential", "position_count_series": [1, 2, 3]},
        warnings=[f"warning-{i}" for i in range(5)],
        report={"full_run_report": {"large": "X" * 10000}}, suggested_verdict="confirmed",
    )


def test_evidence_manifest_pagination_hashes_and_receipts_are_readonly(test_db):
    from research.evidence_service import EvidenceService

    _base_db(test_db)
    service = EvidenceService(test_db)
    with test_db.connect() as conn:
        before = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("research_sessions", "research_id_seq", "research_reviews", "engine_fills")
        }
    manifest = service.get_evidence_manifest("E9000")
    sections = {row["section"] for row in manifest["sections"]}
    assert {"spec", "verdict", "evidence", "warnings", "report", "runs", "fills", "orders", "unfilled"} <= sections
    assert all("content" not in row for row in manifest["sections"])

    pages = []
    cursor = None
    source_hashes = set()
    while True:
        page = service.get_experiment_evidence("E9000", "fills", cursor=cursor, limit=2)
        pages.append(page)
        source_hashes.add(page["source_evidence_hash"])
        assert service.verify_receipt(page["receipt"]) is True
        if page["next_cursor"] is None:
            break
        cursor = page["next_cursor"]
    assert len(pages) == 3
    assert sum(len(page["content"]) for page in pages) == 5
    assert len(source_hashes) == 1
    assert len({page["returned_content_hash"] for page in pages}) == 3
    assert pages[0]["returned_content_hash"] != pages[0]["source_evidence_hash"]

    run_page = service.get_run_evidence("R9000", "fills", limit=2)
    assert len(run_page["content"]) == 2
    with pytest.raises(ValueError):
        service.get_experiment_evidence("E9000", "unknown")
    tampered = dict(pages[0]["receipt"], returned_content_hash="0" * 64)
    with pytest.raises(ValueError, match="hash|receipt"):
        service.verify_receipt(tampered)
    with test_db.connect() as conn:
        after = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in before
        }
    assert after == before

    readonly = Database(test_db.db_path, schema_profile="research", readonly=True)
    assert len(EvidenceService(readonly).get_experiment_evidence("E9000", "warnings", limit=2)["content"]) == 2


def test_default_review_projection_omits_historical_large_objects(test_db):
    from portfolio.registry import fresh_registry
    from portfolio.slots import register_builtin_modules
    from research import sessions, topics
    from research.api import ResearchService
    from research.evidence_service import EvidenceService

    registry = fresh_registry()
    register_builtin_modules(registry)
    service = ResearchService(test_db, registry=registry, topics_dir=test_db.db_path.parent / "topics")
    session = sessions.register_session(test_db, "ai", label="p1a", channel="test")
    topic = service.propose_topic(
        session_id=session["session_id"], title="渐进披露", question="默认包是否保留证据定位能力"
    )
    charter = service.create_charter(
        session_id=session["session_id"], topic_id=topic["id"], claim_scope="bounded",
        objective={"primary": "证据审查"}, axes={"x": ["a", "b"]},
        budget={"max_experiments": 2}, stop_rules={"stop": "done"},
    )

    def make_protocol(supersedes=None, metric="momentum_20"):
        spec = {"metric": metric, "universe": ["AAA.SS"], "horizons": [5]}
        return service.create_protocol(
            session_id=session["session_id"], charter_id=charter["id"], supersedes=supersedes,
            cells=[{
                "family_key": "evidence", "role": "anchor", "evaluation_module": "distribution@1",
                "hypothesis": "验证摘要与下钻不会丢失历史证据", "dimensions": {"metric": metric},
                "planned_spec": spec, "required": True, "expected_information": "可复核证据",
            }],
        ), spec

    old_protocol, old_spec = make_protocol()
    experiments = []

    def complete_experiment(protocol, spec):
        exp = service.propose_experiment(
            session_id=session["session_id"], title=spec["metric"], topic_id=topic["id"],
            evaluation_module="distribution@1", spec=spec,
            hypothesis="验证摘要与下钻不会丢失历史证据", auto_queue=False,
            protocol_cell_id=protocol["cells"][0]["id"],
        )
        lifecycle.transition(test_db, exp["id"], "running")
        lifecycle.transition(test_db, exp["id"], "evaluating")
        verdict.insert_platform_verdict(
            test_db, experiment_id=exp["id"], baseline={"large": "B" * 20000},
            evidence={"performance_grade": "not_applicable", "metric": spec["metric"]},
            warnings=["w1"], report={"full_run_report": {"large": "R" * 30000}},
            suggested_verdict="inconclusive",
        )
        verdict.confirm_verdict(
            test_db, experiment_id=exp["id"], final_verdict="inconclusive",
            reasoning="测试证据投影", session_id=session["session_id"],
        )
        experiments.append(exp)

    complete_experiment(old_protocol, old_spec)
    new_protocol, new_spec = make_protocol(old_protocol["id"], "er_10")
    complete_experiment(new_protocol, new_spec)

    pack = service.build_review_input(topic_id=topic["id"], protocol_id=new_protocol["id"])
    assert pack["input_hash"]
    assert pack["projection_version"]
    encoded = json.dumps(pack, ensure_ascii=False)
    assert "RRRRRRRRRR" not in encoded and "BBBBBBBBBB" not in encoded
    assert "full_run_report" not in encoded
    historical = [e for e in pack["experiments"] if e["experiment_id"] == experiments[0]["id"]][0]
    assert historical["detail_locator"]["experiment_id"] == experiments[0]["id"]
    assert "evidence" not in historical and "report" not in historical
    full = service.build_review_input(
        topic_id=topic["id"], protocol_id=new_protocol["id"], full=True,
    )
    assert len(encoded) < len(json.dumps(full, ensure_ascii=False))
    from research.coverage import bounded_coverage_ok

    assert bounded_coverage_ok(pack["coverage"]) == bounded_coverage_ok(full["coverage"])

    receipt = EvidenceService(test_db).get_experiment_evidence(
        experiments[1]["id"], "warnings"
    )["receipt"]
    assessment = {
        "covered_cell_ids": [new_protocol["cells"][0]["id"]],
        "missing_critical_cell_ids": [], "alternative_explanations": ["替代解释"],
        "next_action": {"kind": "stop_scoped"}, "claim_limit": "仅当前批",
        "holdout_requested": False,
    }
    recorded = service.record_review(
        session_id=session["session_id"], topic_id=topic["id"], protocol_id=new_protocol["id"],
        input_experiment_ids=[experiments[1]["id"]], reviewer_model="reviewer",
        skill_git_hash="hash", assessment=assessment,
        input_hash=pack["input_hash"], evidence_receipts=[receipt],
    )
    assert recorded["input_hash"] == pack["input_hash"]
    with test_db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM research_evidence_access").fetchone()[0] == 1
    with pytest.raises(ValueError, match="receipt|hash|evidence|experiment"):
        service.record_review(
            session_id=session["session_id"], topic_id=topic["id"], protocol_id=new_protocol["id"],
            input_experiment_ids=[experiments[1]["id"]], reviewer_model="reviewer",
            skill_git_hash="hash", assessment=assessment, input_hash=pack["input_hash"],
            evidence_receipts=[dict(receipt, experiment_id="E-NOT-READ")],
        )


def test_cli_readonly_commands_do_not_bootstrap_or_create_sessions(tmp_path):
    research_path = tmp_path / "research.db"
    market_path = tmp_path / "market.db"
    db = Database(research_path, schema_profile="research")
    _base_db(db)
    Database(market_path, schema_profile="market_snapshot")
    with db.connect() as conn:
        before = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("research_sessions", "research_id_seq", "module_drafts", "research_reviews")
        }
    root = Path(__file__).resolve().parents[2]
    base = [
        sys.executable, str(root / "scripts" / "research_cli.py"),
        "--db", str(research_path), "--market-db", str(market_path),
    ]
    result = subprocess.run([*base, "topics"], cwd=root, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr + result.stdout
    rejected = subprocess.run(
        [*base, "--new-ai-session", "must-not-create", "topics"],
        cwd=root, capture_output=True, text=True,
    )
    assert rejected.returncode == 1
    with db.connect() as conn:
        after = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in before
        }
    assert after == before


def test_valid_receipt_verifies_in_two_independent_python_processes(test_db):
    _base_db(test_db)
    root = Path(__file__).resolve().parents[2]
    issue_code = (
        "import json,sys; from data.storage.db import Database; "
        "from research.evidence_service import EvidenceService; "
        "db=Database(sys.argv[1],schema_profile='research'); "
        "print(json.dumps(EvidenceService(db).get_experiment_evidence('E9000','warnings')['receipt']))"
    )
    issued = subprocess.run(
        [sys.executable, "-c", issue_code, str(test_db.db_path)],
        cwd=root, capture_output=True, text=True, check=True,
    )
    receipt_path = test_db.db_path.parent / "receipt.json"
    receipt_path.write_text(issued.stdout.strip().splitlines()[-1], encoding="utf-8")
    verify_code = (
        "import json,sys; from pathlib import Path; from data.storage.db import Database; "
        "from research.evidence_service import EvidenceService; "
        "db=Database(sys.argv[1],schema_profile='research'); "
        "receipt=json.loads(Path(sys.argv[2]).read_text()); "
        "print(EvidenceService(db).verify_receipt(receipt))"
    )
    verified = subprocess.run(
        [sys.executable, "-c", verify_code, str(test_db.db_path), str(receipt_path)],
        cwd=root, capture_output=True, text=True, check=True,
    )
    assert verified.stdout.strip().splitlines()[-1] == "True"
