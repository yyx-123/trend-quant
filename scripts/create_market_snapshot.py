"""创建版本化、只读、可校验的精简行情快照。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv

from core.paths import data_dir, dotenv_path
from data.storage.db import Database
from data.storage.schema import SCHEMA_MARKET_SNAPSHOT

_REQUIRED_SOURCE_TABLES = frozenset({
    "market_data_raw", "market_data_qfq", "instrument_metadata",
    "data_versions", "ex_factors", "trend_daily", "trend_rolling_daily",
})
_READONLY_CONFIG_KEYS = ("strategy", "sw2021_tree")


def _columns(conn, schema: str, table: str) -> list[str]:
    return [
        str(row[1]) for row in conn.execute(
            f'PRAGMA {schema}.table_info("{table}")'
        )
    ]


def create_market_snapshot(source: Path, destination: Path, *, include_indicator_cache=False) -> dict:
    source = source.resolve()
    destination = destination.resolve()
    manifest_path = destination.with_suffix(".json")
    if destination.exists() or manifest_path.exists():
        raise FileExistsError(f"snapshot path already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    temporary = destination.with_name(f".{destination.name}.tmp-{token}")
    temporary_manifest = destination.with_name(f".{destination.name}.manifest-{token}.tmp")
    try:
        Database(temporary, schema_profile="market_snapshot")
        # uri=True 同时启用 ATTACH 的 file:...?mode=ro 源库 URI。
        conn = sqlite3.connect(temporary, timeout=30, uri=True)
        copied = {}
        try:
            conn.execute("ATTACH DATABASE ? AS source", (source.as_uri() + "?mode=ro",))
            source_tables = {
                row[0] for row in conn.execute(
                    "SELECT name FROM source.sqlite_master WHERE type='table'"
                )
            }
            missing = sorted(_REQUIRED_SOURCE_TABLES - source_tables)
            if missing:
                raise RuntimeError(f"source database missing required tables: {missing}")
            conn.execute("BEGIN")
            for table in sorted(SCHEMA_MARKET_SNAPSHOT):
                if table == "indicator_daily" and not include_indicator_cache:
                    continue
                if table not in source_tables:
                    continue
                target_columns = _columns(conn, "main", table)
                source_columns = set(_columns(conn, "source", table))
                common = [name for name in target_columns if name in source_columns]
                if not common:
                    raise RuntimeError(f"no common columns for snapshot table: {table}")
                column_sql = ", ".join(f'"{name}"' for name in common)
                select_columns = [
                    f'COALESCE("{name}", \'L\')'
                    if table == "instrument_metadata" and name == "list_status"
                    else f'"{name}"'
                    for name in common
                ]
                sql = (
                    f'INSERT INTO main."{table}" ({column_sql}) '
                    f'SELECT {", ".join(select_columns)} FROM source."{table}"'
                )
                params: tuple = ()
                if table == "app_config":
                    placeholders = ",".join("?" for _ in _READONLY_CONFIG_KEYS)
                    sql += f" WHERE key IN ({placeholders})"
                    params = _READONLY_CONFIG_KEYS
                conn.execute(sql, params)
                copied[table] = conn.execute(
                    f'SELECT COUNT(*) FROM main."{table}"'
                ).fetchone()[0]
            conn.commit()
            conn.execute("DETACH DATABASE source")
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("VACUUM")
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise RuntimeError(f"snapshot integrity check failed: {integrity}")
        finally:
            conn.close()

        with temporary.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        manifest = {
            "schema_version": 1,
            "created_at": datetime.now().isoformat(),
            "source_db": str(source),
            "snapshot_db": str(destination),
            "sha256": digest,
            "bytes": temporary.stat().st_size,
            "rows": copied,
            "indicator_cache_included": bool(include_indicator_cache),
            "open": {
                "readonly": True,
                "immutable": True,
                "TREND_QUANT_RESEARCH_MARKET_DB_PATH": str(destination),
                "TREND_QUANT_RESEARCH_MARKET_IMMUTABLE": "1",
            },
        }
        temporary_manifest.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        # 同目录硬链接发布：目标已存在时失败，绝不覆盖；临时文件不出现在最终路径。
        os.link(temporary, destination)
        try:
            os.link(temporary_manifest, manifest_path)
        except OSError:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass  # 保留原始发布异常，不让回滚错误覆盖根因。
            raise
        return manifest
    finally:
        for path in (
            temporary, temporary_manifest,
            Path(str(temporary) + "-wal"), Path(str(temporary) + "-shm"),
        ):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass  # 清理失败不得掩盖此前的业务/SQL/发布异常。


def main() -> int:
    load_dotenv(dotenv_path())
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-db", default=str(data_dir() / "trend_quant.db"))
    parser.add_argument("--output", default=None)
    parser.add_argument("--include-indicator-cache", action="store_true")
    args = parser.parse_args()
    output = Path(args.output) if args.output else (
        data_dir() / "research" / "snapshots"
        / ("market_snapshot_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".db")
    )
    try:
        manifest = create_market_snapshot(
            Path(args.source_db), output,
            include_indicator_cache=args.include_indicator_cache,
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **manifest}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
