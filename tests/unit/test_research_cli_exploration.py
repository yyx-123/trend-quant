"""探索控制层 CLI 的轻量端到端测试（tmp-path SQLite）。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from data.storage.db import Database
from research import sessions, topics

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]


def _run(db_path, *args, human=False):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    readonly = args and args[0] in {
        "topics", "modules", "library", "ledger", "status", "get-experiment",
        "coverage", "review-input", "legacy-links",
    }
    session_args = [] if human or readonly else ["--new-ai-session", "cli-exploration-test"]
    return subprocess.run(
        [sys.executable, "scripts/research_cli.py", "--db", str(db_path),
         *session_args, *args],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30, check=False,
    )


def test_charter_protocol_coverage_and_review_input_cli(tmp_path):
    db_path = tmp_path / "cli-exploration.db"
    db = Database(db_path)
    session = sessions.get_or_create_default_human_session(db)
    topic = topics.create_topic(
        db, session_id=session["session_id"], title="CLI 探索课题", question="验证计划命令"
    )
    created = _run(
        db_path, "create-charter", "--topic", topic["id"], "--claim-scope", "bounded",
        "--objective", '{"primary":"mdd_reduction"}',
        "--axes", '{"universe":["csi300","chinext"]}',
        "--budget", '{"max_experiments":2}',
        "--stop-rules", '{"on_exhausted":"stop_scoped"}',
    )
    assert created.returncode == 0, created.stderr + created.stdout
    charter_payload = json.loads(created.stdout)
    assert charter_payload["ok"] is True
    charter_id = charter_payload["charter"]["id"]

    cells = json.dumps([{
        "family_key": "position_stop", "role": "anchor",
        "evaluation_module": "portfolio_backtest@1",
        "hypothesis": "沪深300慢退出语境的止损假设",
        "dimensions": {"universe": "csi300"},
        "planned_spec": {"base": "base-v1@1", "diff": [], "window": ["2022-01-01", "2023-12-31"]},
        "required": True, "expected_information": "验证 CLI 计划格",
    }], ensure_ascii=False)
    protocol_result = _run(db_path, "create-protocol", "--charter", charter_id, "--cells", cells)
    assert protocol_result.returncode == 0, protocol_result.stderr + protocol_result.stdout
    protocol_payload = json.loads(protocol_result.stdout)
    protocol_id = protocol_payload["protocol"]["id"]
    assert protocol_payload["protocol"]["cells"][0]["role"] == "anchor"

    coverage_result = _run(db_path, "coverage", "--topic", topic["id"])
    assert coverage_result.returncode == 0, coverage_result.stderr + coverage_result.stdout
    coverage = json.loads(coverage_result.stdout)
    assert coverage["summary"]["required_cells"]["open"] == 1

    pack_result = _run(db_path, "review-input", "--topic", topic["id"], "--protocol", protocol_id)
    assert pack_result.returncode == 0, pack_result.stderr + pack_result.stdout
    pack = json.loads(pack_result.stdout)
    assert pack["charter"]["id"] == charter_id
    assert pack["protocol"]["id"] == protocol_id


def test_cli_cannot_change_budget_even_with_default_human_session(tmp_path):
    db_path = tmp_path / "cli-budget.db"
    db = Database(db_path)
    session = sessions.get_or_create_default_human_session(db)
    topic = topics.create_topic(
        db, session_id=session["session_id"], title="CLI 预算边界", question="禁止默认人工会话提额"
    )
    first = _run(
        db_path, "create-charter", "--topic", topic["id"], "--claim-scope", "bounded",
        "--objective", '{"primary":"sharpe"}', "--axes", '{}',
        "--budget", '{"max_experiments":1}', "--stop-rules", '{}', human=True,
    )
    assert first.returncode == 0, first.stderr + first.stdout
    charter_id = json.loads(first.stdout)["charter"]["id"]
    second = _run(
        db_path, "create-charter", "--topic", topic["id"], "--claim-scope", "bounded",
        "--objective", '{"primary":"sharpe"}', "--axes", '{}',
        "--budget", '{"max_experiments":99}', "--stop-rules", '{}',
        "--supersedes", charter_id, human=True,
    )
    assert second.returncode == 1
    assert "AI-facing service" in second.stdout
