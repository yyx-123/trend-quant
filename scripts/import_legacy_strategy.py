"""按需导入一个历史策略版本为本地 Research 基线。"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv

from core.paths import dotenv_path, research_db_path
from data.storage.db import Database
from portfolio import library
from portfolio.registry import fresh_registry
from portfolio.slots import register_builtin_modules
from portfolio.strategy import parse_strategy_yaml
from research.bootstrap import initialize_research_id_seq, validate_research_db_path
from research.legacy import create_legacy_link
from research.modules import load_reviewed_modules

load_dotenv(dotenv_path())


def import_version(source_path: Path, target_path: Path, version_id: str) -> dict:
    source_path = source_path.resolve()
    target_path = validate_research_db_path(target_path.resolve())
    source = sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    source.execute("PRAGMA query_only=ON")
    try:
        row = source.execute(
            "SELECT * FROM portfolio_strategy_versions WHERE id = ?", (version_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"legacy strategy version not found: {version_id}")
        original = dict(row)
    finally:
        source.close()

    target = Database(target_path, schema_profile="research")
    initialize_research_id_seq(target)
    registry = fresh_registry()
    register_builtin_modules(registry)
    load_reviewed_modules(target, registry)
    config = parse_strategy_yaml(original["config_yaml"], registry)
    archive = {
        "source_db": str(source_path),
        "original_strategy_version_id": original["id"],
        "original_strategy_id": original["strategy_id"],
        "original_version": int(original["version"]),
        "original_parent_version_id": original["parent_version_id"],
        "original_experiment_id": original["experiment_id"],
        "original_config_hash": original["config_hash"],
        "normalized_config_hash": config.config_hash(),
        "original_config_yaml": original["config_yaml"],
    }
    existing = library.get_version_by_hash(target, config.config_hash())
    action = "reused"
    if existing is None:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", original["strategy_id"]).strip("-") or "strategy"
        legacy_line = f"legacy-{slug}-v{int(original['version'])}"
        library.ensure_strategy(
            target, legacy_line,
            name=f"Legacy {original['strategy_id']} v{original['version']}",
            description="按需导入的扁平历史基线；原始血缘见 research_legacy_links",
            created_by="legacy_import",
        )
        existing = library.add_version(
            target, legacy_line, config, created_by="legacy_import",
            experiment_id=None, parent_version_id=None,
        )
        action = "imported"
        archive["import_mode"] = "flattened_root"
    else:
        archive["import_mode"] = "identical_hash_reuse"

    with target.connect() as conn:
        links = conn.execute(
            "SELECT id, archive_json FROM research_legacy_links WHERE strategy_version_id = ?",
            (existing["id"],),
        ).fetchall()
    for link in links:
        saved = json.loads(link["archive_json"] or "{}")
        if (
            saved.get("source_db") == archive["source_db"]
            and saved.get("original_strategy_version_id") == version_id
        ):
            return {
                "ok": True, "action": "idempotent", "version": existing,
                "legacy_link_id": link["id"],
            }
    link = create_legacy_link(
        target, strategy_version_id=existing["id"], archive=archive,
        replay_reason="按需导入历史策略基线",
    )
    return {"ok": True, "action": action, "version": existing, "legacy_link_id": link["id"]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-db", required=True)
    parser.add_argument("--target-db", default=str(research_db_path()))
    parser.add_argument("--version-id", required=True)
    args = parser.parse_args()
    try:
        result = import_version(Path(args.source_db), Path(args.target_db), args.version_id)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
