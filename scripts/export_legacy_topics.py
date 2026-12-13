"""只读导出历史课题轻量清单，不迁移 Engine/verdict 全量证据。"""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def export_legacy_topics(source: Path, output: Path) -> dict:
    source = source.resolve()
    conn = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        rows = conn.execute(
            "SELECT * FROM research_topics ORDER BY id"
        ).fetchall()
        topics = []
        for row in rows:
            experiments = conn.execute(
                """SELECT id, title, evaluation_module, subject_key, status,
                          parent_experiment_id, spec_json
                   FROM research_experiments WHERE topic_id = ? ORDER BY id""",
                (row["id"],),
            ).fetchall()
            topic_dirs = sorted(
                str(path.relative_to(ROOT))
                for path in (ROOT / "research" / "topics").glob(f"{row['id']}_*")
            ) if (ROOT / "research" / "topics").exists() else []
            topics.append({
                "id": row["id"], "title": row["title"], "question": row["question"],
                "status": row["status"], "conclusion": row["conclusion"],
                "conclusion_grade": row["conclusion_grade"],
                "archive_dirs": topic_dirs,
                "experiments": [
                    {
                        **{k: exp[k] for k in (
                            "id", "title", "evaluation_module", "subject_key",
                            "status", "parent_experiment_id",
                        )},
                        "spec": json.loads(exp["spec_json"] or "{}"),
                    }
                    for exp in experiments
                ],
            })
        payload = {
            "schema_version": 1,
            "generated_at": datetime.now().isoformat(),
            "source_db": str(source),
            "source_user_version": conn.execute("PRAGMA user_version").fetchone()[0],
            "topic_count": len(topics),
            "topics": topics,
            "note": "轻量历史登记；旧 verdict 不继承，重跑需新 ID、快照与 holdout 授权。",
        }
    finally:
        conn.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-db", default=str(ROOT / "data" / "trend_quant.db"))
    parser.add_argument(
        "--output", default=str(ROOT / "data" / "research" / "legacy_research_topics.json")
    )
    args = parser.parse_args()
    payload = export_legacy_topics(Path(args.source_db), Path(args.output))
    print(json.dumps({"ok": True, "topics": payload["topic_count"], "output": args.output},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
