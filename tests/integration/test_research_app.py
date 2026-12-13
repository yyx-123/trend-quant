"""独立 research_app 的装配、数据库和页面边界。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from data.storage import db as db_module
from data.storage.db import Database
from research_app.main import create_research_app

ROOT = Path(__file__).resolve().parents[2]


def test_research_app_runs_without_core_db_or_core_navigation(tmp_path, monkeypatch):
    market = Database(tmp_path / "market.db", schema_profile="market_snapshot")
    research_path = tmp_path / "research.db"
    monkeypatch.setattr(db_module, "_db_instance", None)
    application = create_research_app(
        db_path=research_path,
        market_db_path=market.db_path,
        topics_dir=tmp_path / "topics",
        start_worker=False,
    )
    with TestClient(application) as client:
        root = client.get("/", follow_redirects=False)
        assert root.status_code in (302, 303, 307)
        assert root.headers["location"] == "/research-ledger"
        page = client.get("/research-ledger")
        assert page.status_code == 200
        assert "本地研究工作台" in page.text
        assert "实盘清单" not in page.text
        assert "退出" not in page.text
        assert application.state.research_db.db_path == research_path
        assert application.state.market_db.readonly is True
        from portfolio import library

        # 新研究库必须自带默认策略基线，否则第一个创建型实验会在入口被拒。
        assert library.get_version(application.state.research_db, "blank-base@1") is not None
        assert library.get_version(application.state.research_db, "base-v1@1") is not None
        with application.state.research_db.connect() as conn:
            seq = dict(conn.execute("SELECT name, value FROM research_id_seq").fetchall())
        assert seq["research_topics"] == 100
    assert db_module._db_instance is None


def test_research_app_refuses_production_database_before_open(tmp_path, monkeypatch):
    production = tmp_path / "production.db"
    market = Database(tmp_path / "market.db", schema_profile="market_snapshot")
    monkeypatch.setattr("research.bootstrap.default_db_path", lambda: production)
    application = create_research_app(
        db_path=production, market_db_path=market.db_path, start_worker=False
    )
    with pytest.raises(ValueError, match="refuses the Production SQLite"), TestClient(application):
        pass
    assert not production.exists()


def test_research_app_resolves_default_paths_at_startup(tmp_path, monkeypatch):
    research = tmp_path / "lazy-research.db"
    market = Database(tmp_path / "lazy-market.db", schema_profile="market_snapshot")
    topics = tmp_path / "lazy-topics"
    application = create_research_app(start_worker=False)
    monkeypatch.setenv("TREND_QUANT_RESEARCH_DB_PATH", str(research))
    monkeypatch.setenv("TREND_QUANT_RESEARCH_MARKET_DB_PATH", str(market.db_path))
    monkeypatch.setenv("TREND_QUANT_RESEARCH_TOPICS_DIR", str(topics))
    with TestClient(application):
        assert application.state.research_db.db_path == research
        assert application.state.research_service.topics_dir == topics


def test_importing_research_app_does_not_import_core_main():
    code = (
        "import sys; import research_app.main; "
        "print('app.main' in sys.modules)"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"
