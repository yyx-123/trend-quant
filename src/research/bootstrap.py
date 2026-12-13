"""新 Research SQLite 的幂等初始化。"""

from __future__ import annotations

from pathlib import Path

from core.paths import default_db_path


def validate_research_db_path(path) -> Path:
    resolved = Path(path).resolve()
    if resolved == default_db_path().resolve():
        raise ValueError(
            "research runtime refuses the Production SQLite database; "
            "configure an independent Research SQLite path"
        )
    return resolved


def seed_research_library(db, registry) -> dict[str, str]:
    """按需重建默认策略基线（blank-base / base-v1 / bench-*），幂等。

    提实验入口会先校验 spec.base 已在策略库；新 Research 库按方案不复制
    旧策略库，所以必须在初始化时种入默认基线，否则第一个创建型实验
    会在入口被拒（"spec.base version not in library"）。
    """
    from portfolio.seed import seed_default_library

    return seed_default_library(db, registry)


RESEARCH_ID_HIGH_WATER = {
    "research_topics": 100,
    "research_experiments": 1000,
    "research_runs": 1000,
    "research_verdicts": 1000,
    "holdout_tokens": 100,
}


def initialize_research_id_seq(db) -> dict[str, int]:
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for name, value in RESEARCH_ID_HIGH_WATER.items():
            conn.execute(
                """INSERT INTO research_id_seq(name, value) VALUES (?, ?)
                   ON CONFLICT(name) DO UPDATE SET value = MAX(value, excluded.value)""",
                (name, value),
            )
        rows = conn.execute(
            "SELECT name, value FROM research_id_seq ORDER BY name"
        ).fetchall()
    return {str(row["name"]): int(row["value"]) for row in rows}
