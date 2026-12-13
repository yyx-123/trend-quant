"""轻量历史清单与按需策略基线导入工具。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from data.storage.db import Database
from portfolio import library
from portfolio.registry import fresh_registry
from portfolio.seed import seed_default_library
from portfolio.slots import register_builtin_modules
from research import sessions, topics

ROOT = Path(__file__).resolve().parents[2]


def _run(script: str, *args: str):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / script), *args],
        cwd=ROOT, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, check=False,
    )


def test_export_legacy_topics_is_lightweight_and_readonly(tmp_path):
    source = Database(tmp_path / "legacy.db")
    session = sessions.get_or_create_default_human_session(source)
    topics.create_topic(
        source, session_id=session["session_id"], title="旧课题", question="轻量登记"
    )
    output = tmp_path / "manifest" / "legacy.json"
    result = _run(
        "export_legacy_topics.py", "--source-db", str(source.db_path),
        "--output", str(output),
    )
    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["topic_count"] == 1
    assert payload["topics"][0]["id"] == "T001"
    assert "engine_daily_nav" not in output.read_text(encoding="utf-8")


def _custom_version(db, registry):
    library.ensure_strategy(db, "custom-line")
    first = library.add_version_yaml(db, "custom-line", """
name: custom-v1
universe: {module: static_list@1, params: {symbols: [AAA001.SS]}}
signal: {module: always_entry@1, params: {}}
rank: {module: by_freshness@1, params: {}}
sizing: {module: all_in@1, params: {}}
portfolio_risk: []
position_risk: {module: none@1, params: {}}
execution: {module: tail_session@1, params: {slippage_base: 0.0, slippage_tail: 0.0}}
""", registry)
    return library.add_version_yaml(db, "custom-line", """
name: custom-v2
universe: {module: static_list@1, params: {symbols: [BBB002.SS]}}
signal: {module: always_entry@1, params: {}}
rank: {module: by_freshness@1, params: {}}
sizing: {module: all_in@1, params: {}}
portfolio_risk: []
position_risk: {module: none@1, params: {}}
execution: {module: tail_session@1, params: {slippage_base: 0.0, slippage_tail: 0.0}}
""", registry, parent_version_id=first["id"])


def test_import_legacy_strategy_reuses_hash_and_flattens_parent(tmp_path):
    source = Database(tmp_path / "source.db")
    source_registry = fresh_registry()
    register_builtin_modules(source_registry)
    seed_default_library(source, source_registry)
    custom = _custom_version(source, source_registry)

    target = Database(tmp_path / "target.db", schema_profile="research")
    target_registry = fresh_registry()
    register_builtin_modules(target_registry)
    seed_default_library(target, target_registry)

    reused = _run(
        "import_legacy_strategy.py", "--source-db", str(source.db_path),
        "--target-db", str(target.db_path), "--version-id", "base-v1@1",
    )
    assert reused.returncode == 0, reused.stderr + reused.stdout
    reused_payload = json.loads(reused.stdout)
    assert reused_payload["action"] == "reused"
    assert reused_payload["version"]["id"] == "base-v1@1"

    imported = _run(
        "import_legacy_strategy.py", "--source-db", str(source.db_path),
        "--target-db", str(target.db_path), "--version-id", custom["id"],
    )
    assert imported.returncode == 0, imported.stderr + imported.stdout
    imported_payload = json.loads(imported.stdout)
    assert imported_payload["action"] == "imported"
    version = imported_payload["version"]
    assert version["id"] == "legacy-custom-line-v2@1"
    assert version["parent_version_id"] is None

    repeated = _run(
        "import_legacy_strategy.py", "--source-db", str(source.db_path),
        "--target-db", str(target.db_path), "--version-id", custom["id"],
    )
    assert json.loads(repeated.stdout)["action"] == "idempotent"
    with target.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM research_legacy_links WHERE strategy_version_id = ?",
            (version["id"],),
        ).fetchone()[0] == 1
