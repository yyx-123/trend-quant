"""研究 CLI 与已删除 MCP 的能力对等测试。"""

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


def _run(db_path: Path, *args: str, ai: bool = False) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    session = ["--new-ai-session", "cli-parity-test"] if ai else []
    return subprocess.run(
        [sys.executable, "scripts/research_cli.py", "--db", str(db_path), *session, *args],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=30, check=False,
    )


def test_cli_lists_modules_and_reads_experiment_detail_and_status(tmp_path):
    db = Database(tmp_path / "cli-parity.db")
    session = sessions.get_or_create_default_human_session(db)
    topic = topics.create_topic(
        db, session_id=session["session_id"], title="CLI 对等", question="验证查询入口"
    )
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_experiments
               (id, title, owner_session, created_by, topic_id, evaluation_module,
                subject_key, spec_json, hypothesis, status)
               VALUES ('E9001', 'CLI 状态', ?, 'human', ?, 'portfolio_backtest@1',
                       'cli-parity', '{}', '查询状态', 'queued')""",
            (session["session_id"], topic["id"]),
        )

    modules = _run(db.db_path, "modules", "--slot", "signal")
    assert modules.returncode == 0, modules.stderr + modules.stdout
    payload = json.loads(modules.stdout)
    assert payload["ok"] is True
    assert any(row["key"] == "macd_cross@1" for row in payload["modules"])

    detail = _run(db.db_path, "get-experiment", "E9001")
    assert detail.returncode == 0, detail.stderr + detail.stdout
    assert json.loads(detail.stdout)["experiment"]["id"] == "E9001"

    status = _run(db.db_path, "status", "E9001")
    assert status.returncode == 0, status.stderr + status.stdout
    assert json.loads(status.stdout)["status"]["status"] == "queued"


def test_cli_proposes_reviewed_dsl_module(tmp_path):
    db_path = tmp_path / "cli-module.db"
    Database(db_path)
    result = _run(
        db_path,
        "propose-module", "--slot", "signal", "--name", "cli_dsl_ma20",
        "--version", "1", "--kind", "dsl",
        "--source", "cross_above(close, sma(close, 20))",
        ai=True,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["draft"]["status"] == "reviewed"
    assert payload["draft"]["id"].startswith("M")
    # 新 CLI 进程必须恢复 reviewed 动态模块，而不是只加载内置模块。
    listed = _run(db_path, "modules", "--slot", "signal")
    assert listed.returncode == 0, listed.stderr + listed.stdout
    modules = json.loads(listed.stdout)["modules"]
    assert any(row["key"] == "cli_dsl_ma20@1" and row["kind"] == "dsl" for row in modules)


def test_cli_linux_requires_explicit_research_db_path(tmp_path, monkeypatch):
    import runpy

    market = Database(tmp_path / "market.db", schema_profile="market_snapshot")
    monkeypatch.delenv("TREND_QUANT_RESEARCH_DB_PATH", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    cli = runpy.run_path(str(ROOT / "scripts" / "research_cli.py"))
    with pytest.raises(ValueError, match="Linux requires an explicit"):
        cli["_service"](None, str(market.db_path))


def test_cli_explicit_db_keeps_configured_topics_dir(tmp_path, monkeypatch):
    import runpy

    market = Database(tmp_path / "market.db", schema_profile="market_snapshot")
    configured = tmp_path / "configured-topics"
    monkeypatch.setenv("TREND_QUANT_RESEARCH_TOPICS_DIR", str(configured))
    cli = runpy.run_path(str(ROOT / "scripts" / "research_cli.py"))
    service = cli["_service"](str(tmp_path / "research.db"), str(market.db_path))
    assert service.topics_dir == configured


def test_cli_explicit_db_without_env_uses_sidecar_topics_dir(tmp_path, monkeypatch):
    import runpy

    market = Database(tmp_path / "market.db", schema_profile="market_snapshot")
    monkeypatch.delenv("TREND_QUANT_RESEARCH_TOPICS_DIR", raising=False)
    cli = runpy.run_path(str(ROOT / "scripts" / "research_cli.py"))
    research = tmp_path / "probe" / "research.db"
    service = cli["_service"](str(research), str(market.db_path))
    assert service.topics_dir == research.parent / "research_topics"

    explicit = tmp_path / "explicit-topics"
    service = cli["_service"](str(research), str(market.db_path), str(explicit))
    assert service.topics_dir == explicit


def test_cli_rejects_production_database_before_service_construction():
    result = _run(ROOT / "data" / "trend_quant.db", "topics")
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "refuses the Production SQLite" in payload["error"]


def test_cli_default_creates_independent_research_database(tmp_path):
    market = Database(tmp_path / "market.db", schema_profile="market_snapshot")
    research_path = tmp_path / "default-research.db"
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["TREND_QUANT_RESEARCH_DB_PATH"] = str(research_path)
    env["TREND_QUANT_RESEARCH_MARKET_DB_PATH"] = str(market.db_path)
    env["TREND_QUANT_RESEARCH_TOPICS_DIR"] = str(tmp_path / "topics")
    result = subprocess.run(
        [
            sys.executable, "scripts/research_cli.py", "--new-ai-session", "default-db-test",
            "propose-topic", "--title", "独立默认库", "--question", "验证默认路径",
        ],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert json.loads(result.stdout)["id"] == "T101"
    research = Database(research_path, schema_profile="research", readonly=True)
    with research.connect() as conn:
        names = {
            row["name"] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert "research_topics" in names
    assert "users" not in names
    assert "market_data_qfq" not in names
    from portfolio import library

    assert library.get_version(research, "blank-base@1") is not None
