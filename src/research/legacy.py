"""新旧课题、实验和策略基线的只读审计映射。"""

from __future__ import annotations

from research.ledger import dumps, loads, row_to_dict


def create_legacy_link(
    db,
    *,
    topic_id: str | None = None,
    experiment_id: str | None = None,
    strategy_version_id: str | None = None,
    legacy_topic_id: str | None = None,
    legacy_experiment_id: str | None = None,
    archive: dict | None = None,
    replay_reason: str = "",
) -> dict:
    if not (topic_id or experiment_id or strategy_version_id):
        raise ValueError("at least one new research reference is required")
    with db.connect() as conn:
        cursor = conn.execute(
            """INSERT INTO research_legacy_links
               (topic_id, experiment_id, strategy_version_id,
                legacy_topic_id, legacy_experiment_id, archive_json, replay_reason)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                topic_id, experiment_id, strategy_version_id,
                legacy_topic_id, legacy_experiment_id,
                dumps(archive or {}), str(replay_reason or ""),
            ),
        )
        link_id = int(cursor.lastrowid)
    return get_legacy_link(db, link_id)


def get_legacy_link(db, link_id: int) -> dict | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM research_legacy_links WHERE id = ?", (int(link_id),)
        ).fetchone()
    return _expand(row_to_dict(row))


def list_legacy_links(db, *, topic_id: str | None = None) -> list[dict]:
    sql = "SELECT * FROM research_legacy_links"
    params: tuple = ()
    if topic_id:
        sql += " WHERE topic_id = ?"
        params = (topic_id,)
    sql += " ORDER BY id"
    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_expand(row_to_dict(row)) for row in rows]


def _expand(row: dict | None) -> dict | None:
    if row is not None:
        row["archive"] = loads(row.get("archive_json"), {})
    return row
