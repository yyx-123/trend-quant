"""Research ID 高水位与 legacy 审计映射。"""

from __future__ import annotations

import sqlite3

import pytest

from data.storage.db import Database
from research import legacy, sessions, topics
from research.bootstrap import initialize_research_id_seq


def test_research_bootstrap_seeds_default_library_idempotently(tmp_path):
    from portfolio import library
    from portfolio.registry import fresh_registry
    from portfolio.slots import register_builtin_modules
    from research.bootstrap import seed_research_library

    db = Database(tmp_path / "research.db", schema_profile="research")
    registry = fresh_registry()
    register_builtin_modules(registry)
    first = seed_research_library(db, registry)
    assert first["blank-base"] == "blank-base@1"
    assert first["base-v1"] == "base-v1@1"

    def version_count() -> int:
        with db.connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM portfolio_strategy_versions").fetchone()[0]

    assert version_count() == len(first)
    assert seed_research_library(db, registry) == first
    assert version_count() == len(first)
    assert library.get_version(db, "blank-base@1")["id"] == "blank-base@1"


def test_highwater_and_legacy_links_are_persistent_and_append_only(tmp_path):
    db = Database(tmp_path / "research.db", schema_profile="research")
    first = initialize_research_id_seq(db)
    assert first["research_topics"] == 100
    assert initialize_research_id_seq(db) == first
    session = sessions.get_or_create_default_human_session(db)
    topic = topics.create_topic(
        db, session_id=session["session_id"], title="新框架课题", question="验证 ID"
    )
    assert topic["id"] == "T101"

    link = legacy.create_legacy_link(
        db, topic_id=topic["id"], legacy_topic_id="T001",
        archive={"source_db": "legacy.db", "report": "docs/T001.md"},
        replay_reason="新框架重跑",
    )
    assert link["archive"]["source_db"] == "legacy.db"
    assert legacy.list_legacy_links(db, topic_id=topic["id"]) == [link]
    with db.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE research_legacy_links SET replay_reason='改写' WHERE id=?", (link["id"],))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM research_legacy_links WHERE id=?", (link["id"],))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO research_legacy_links(legacy_topic_id) VALUES ('T002')"
            )
