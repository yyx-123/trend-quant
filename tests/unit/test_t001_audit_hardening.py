"""T001 核查（外部复核）暴露问题的加固钉子。

与审查循环的 roundN 钉子分开：本文件钉的是"**核查**发现的问题"——其中多数
不是"某处写错了"，而是"修复只做了一半 / 门恒真 / 台账口径与文档矛盾"：

1. run 开工前的「枚举 ↔ 建表 CHECK」守卫（B1 类事故的失败点前移）；
2. plateau `unknown` 不再当作通过（R1-P2-6 的收口，24 轮未改）；
3. 课题量化摘要排除复现（N8 之后 T001 复算会翻成 refuted 的口径冲突）；
4. holdout token id 不可猜（R23-P1a 只撤了 MCP 裸参数、未改 id 空间）；
5. 血缘指纹带脏树标记（E0011/E0012 记的提交号复现不出来）；
6. live_lists 存量迁移真原子（executescript 隐式提交，R25A-F7）。
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess

import pytest

from data.storage.db import Database

# ---------------------------------------------------------------------------
# 1. 开工前守卫：schema 与枚举失同步 → run 开始时即失败
# ---------------------------------------------------------------------------

_LEGACY_UNFILLED_DDL = """
CREATE TABLE engine_unfilled (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES engine_runs(run_id),
    order_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    decision_date TEXT NOT NULL,
    reason TEXT NOT NULL CHECK(reason IN
        ('limit_up','limit_down','suspended','t1_block','insufficient_cash','lot_rounding')),
    intent_snapshot_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT DEFAULT (datetime('now','localtime'))
);
"""


def _downgrade_unfilled_to_legacy(path) -> None:
    raw = sqlite3.connect(path)
    raw.executescript("DROP TABLE engine_unfilled;\n" + _LEGACY_UNFILLED_DDL)
    raw.commit()
    raw.close()


def test_begin_run_ok_on_fresh_schema(tmp_path):
    """正向：schema 与枚举一致时，开工守卫不得误伤。"""
    from engine.store import EngineStore

    db = Database(tmp_path / "fresh.db")
    store = EngineStore(db, "R-GUARD-OK")
    store.begin_run(
        kind="backtest", strategy_ref="test", config_hash="h",
        resolved_config_yaml="x", data_version=1,
    )
    with db.connect() as conn:
        status = conn.execute(
            "SELECT status FROM engine_runs WHERE run_id = 'R-GUARD-OK'"
        ).fetchone()["status"]
    assert status == "running"


def test_begin_run_rejects_schema_drift_before_work(tmp_path):
    """负向（B1 事故形态）：CHECK 缺 below_min_order → 开工即 RuntimeError。

    关键在"**开工前**"：旧行为要等长回测跑完、finish_run 落库时才
    IntegrityError（E0004 白烧 16.4 分钟）。这里断言守卫在 begin_run 抛错，
    且 run 行未落库（失败不留下"running 孤儿"）。
    """
    from engine.store import EngineStore, _schema_reason_whitelist, verify_unfilled_reason_schema

    path = tmp_path / "drift.db"
    db = Database(path)
    _downgrade_unfilled_to_legacy(path)     # 造出事故当时的 schema
    # 直接调用也拦得住（守卫本身）
    with db.connect() as conn:
        assert "below_min_order" not in (_schema_reason_whitelist(conn) or set())
        with pytest.raises(RuntimeError, match="失同步"):
            verify_unfilled_reason_schema(conn)

    store = EngineStore(db, "R-GUARD-DRIFT")
    with pytest.raises(RuntimeError, match="below_min_order"):
        store.begin_run(
            kind="backtest", strategy_ref="test", config_hash="h",
            resolved_config_yaml="x", data_version=1,
        )
    with db.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM engine_runs WHERE run_id = 'R-GUARD-DRIFT'"
        ).fetchone()[0] == 0, "守卫失败不得留下 run 行"


# ---------------------------------------------------------------------------
# 2. plateau unknown 不再当通过
# ---------------------------------------------------------------------------


def _confirming_evidence(plateau) -> dict:
    return {
        "deltas_vs_base": {"delta_sharpe": 0.8, "delta_annual_return": 0.05,
                           "delta_max_drawdown": 0.0, "delta_turnover": None},
        "stats": {"paired": {"t_stat": 3.0, "dsr_on_diff": 0.1, "n_pairs": 200}},
        "plateau": plateau,
        "regime_split": {},
    }


def test_plateau_unknown_and_peak_do_not_confirm():
    """高原门：`unknown`（探查过但证据不足）与 `peak` 同路不放行。

    历史行为是 `plateau.get("verdict") != "peak"` → unknown 静默通过
    （R1-P2-6 指出、24 轮未收口）。同时确认设计例外仍然成立：
    `plateau is None`（模块互换类 diff，无参数高原可言）不阻断，
    由 plateau_evidence_absent 告警显式可见。
    """
    from research.verdict_rules import suggest_backtest_verdict

    assert suggest_backtest_verdict(_confirming_evidence({"verdict": "plateau"})) == "confirmed"
    assert suggest_backtest_verdict(_confirming_evidence(None)) == "confirmed"  # 设计例外
    assert suggest_backtest_verdict(
        _confirming_evidence({"verdict": "unknown", "reason": "no neighbors"})
    ) == "inconclusive", "证据不足的高原探查不得放行"
    assert suggest_backtest_verdict(
        _confirming_evidence({"verdict": "peak"})
    ) == "inconclusive"


# ---------------------------------------------------------------------------
# 3. 课题量化摘要排除复现
# ---------------------------------------------------------------------------

_TOPIC_INSERT = (
    "INSERT INTO research_topics (id, title, question, owner_session, created_by,"
    " created_at, status) VALUES (?, 'T', 'Q', 'sess', 'human', datetime('now'), 'open')"
)
_EXP_INSERT = (
    "INSERT INTO research_experiments (id, title, owner_session, created_by,"
    " created_at, topic_id, evaluation_module, subject_key, spec_json, hypothesis,"
    " status, attempt_index, is_reproduction)"
    " VALUES (?, ?, 'sess', 'ai', datetime('now'), 'T001', 'portfolio_backtest@1',"
    " 'base-v1', ?, 'h', 'verdicted', ?, ?)"
)


def _seed_topic_with_repro(db, *, repro_verdict: str, second_is_reproduction: bool = True):
    """一条主实验 + 一条同 spec 实验（复现或独立，取决于 second_is_reproduction）。"""
    evidence = json.dumps({
        "deltas_vs_base": {"delta_sharpe": 0.1},
        "stats": {"paired": {"psr_on_diff": 0.6, "t_stat": 0.3, "n_pairs": 500,
                             "delta_sharpe_band": {"low": -0.1, "high": 0.2}}},
    })
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO research_sessions (session_id, kind, label, channel)"
            " VALUES ('sess', 'human', 't', 'web')"
        )
        conn.execute(_TOPIC_INSERT, ("T001",))
        conn.execute(_EXP_INSERT, ("E0001", "主实验", "{}", 1, 0))
        conn.execute(
            _EXP_INSERT,
            ("E0002", "第二条", "{}", 2, 1 if second_is_reproduction else 0),
        )
        for exp_id, verdict in (("E0001", "inconclusive"), ("E0002", repro_verdict)):
            conn.execute(
                "INSERT INTO research_verdicts (experiment_id, generated_at,"
                " baseline_json, evidence_json, warnings_json, report_json,"
                " suggested_verdict, final_verdict, reasoning, attempt_index_snapshot)"
                " VALUES (?, datetime('now'), '{}', ?, '[]', '{}', ?, ?, 'r', 1)",
                (exp_id, evidence, verdict, verdict),
            )


def test_conclusion_summary_excludes_reproductions(tmp_path):
    """复现（is_reproduction=1）不进家族：T001 复算不被 E0011 的 rejected 翻转。

    改前行为：复现与非复现实验同权 → counts/家族都算它 → 建议分级从
    insufficient-evidence 变 refuted（T001 实测如此）。本用例给出对照：
    同样一条 rejected 但**不是**复现时，分级必须真的翻成 refuted——证明
    "过滤"是差异来源，而不是分级算不出来的巧合。
    """
    from research.conclusion import build_conclusion_summary

    db = Database(tmp_path / "repro.db")
    _seed_topic_with_repro(db, repro_verdict="rejected")
    summary = build_conclusion_summary(db, "T001")
    assert summary["suggested_grade"] == "insufficient-evidence", summary
    assert summary["verdict_counts"] == {"inconclusive": 1}, "复现不得进 verdict 计数"
    assert summary["fdr"]["n_tested"] == 1, "复现不得进 FDR 家族"
    repro = summary["reproductions"]
    assert repro["n"] == 1 and repro["verdict_counts"] == {"rejected": 1}
    assert repro["experiments"] == ["E0002"]

    # 对照组：同样一条 rejected，但**不是**复现 → 分级确实会翻转
    db2 = Database(tmp_path / "repro2.db")
    _seed_topic_with_repro(db2, repro_verdict="rejected", second_is_reproduction=False)
    flipped = build_conclusion_summary(db2, "T001")
    assert flipped["suggested_grade"] == "refuted", flipped
    assert flipped["reproductions"]["n"] == 0


# ---------------------------------------------------------------------------
# 4. holdout token id 不可猜
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"^H\d{4}-[0-9a-f]{12}$")


def test_holdout_token_id_is_unguessable(tmp_path):
    """token id 不再是可枚举的 4 位顺序号（R23-P1a：可猜 = 自授权凭证）。

    形态保留"顺序号前缀"（人类审计"第几号放行"）+ 12 位随机十六进制后缀。
    """
    from research.holdout import grant_token

    db = Database(tmp_path / "token.db")
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO research_sessions (session_id, kind, label, channel)"
            " VALUES ('human-default', 'human', 't', 'web')"
        )
    first = grant_token(db, session_id="human-default", purpose="钉子 A")
    second = grant_token(db, session_id="human-default", purpose="钉子 B")
    for token in (first, second):
        assert _TOKEN_RE.match(token["id"]), token["id"]
    assert first["id"] != second["id"]
    assert first["id"].split("-")[0] != first["id"], "只有顺序号段 = 仍可猜"
    # 随机段 ≥ 48bit：同前缀的两次发放后缀必须不同（不同猜测空间）
    assert first["id"].split("-")[1] != second["id"].split("-")[1]


# ---------------------------------------------------------------------------
# 5. 血缘指纹：脏树可见
# ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("git") is None, reason="需要 git")
def test_git_hash_marks_dirty_worktree(tmp_path, monkeypatch):
    """`<sha>` → 工作树有改动时 `<sha>-dirty+N`（E0011/E0012 复现不出来的根因）。

    用临时仓库驱动（不碰真实工作树）：干净时无后缀；改一个文件后带
    `-dirty+1`；未跟踪文件同样计入。
    """
    from core.provenance import current_git_hash

    repo = tmp_path / "repo"
    repo.mkdir()
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def _git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                       env={**__import__("os").environ, **env})

    _git("init", "-q")
    (repo / "tracked.txt").write_text("a\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-q", "-m", "init")

    monkeypatch.chdir(repo)
    clean = current_git_hash()
    assert re.match(r"^[0-9a-f]{7,}$", clean), clean

    (repo / "tracked.txt").write_text("b\n", encoding="utf-8")
    dirty = current_git_hash()
    assert dirty.startswith(clean) and dirty.endswith("-dirty+1"), dirty

    (repo / "untracked.txt").write_text("x\n", encoding="utf-8")
    assert current_git_hash().endswith("-dirty+2")


# ---------------------------------------------------------------------------
# 6. live_lists 存量迁移原子性
# ---------------------------------------------------------------------------

_LEGACY_LIVE_LISTS_DDL = """
CREATE TABLE portfolio_live_lists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    list_date TEXT NOT NULL,
    strategy_version_id TEXT NOT NULL,
    as_of TEXT NOT NULL,
    engine_run_id TEXT,
    target_json TEXT NOT NULL DEFAULT '{}',
    reconcile_json TEXT,
    reconciled_at TEXT,
    created_at TEXT DEFAULT (datetime('now','localtime')),
    UNIQUE(list_date, strategy_version_id)
);
"""


def test_live_lists_migration_is_atomic(tmp_path, monkeypatch):
    """旧 schema（无 user_id）迁移中失败 → 整段回滚，不留半成品。

    改前：迁移段用 `executescript`，其**隐式提交**会把 `RENAME TO _old` 落盘
    （SQLite 实测：executescript 后 in_transaction=False、ROLLBACK 失效），
    中途失败即留下"旧表已改名、新表没建成"的坏状态。本用例注入一条非法语句
    制造失败：修好后原表与行必须完好、且不留 `_old` 残留。
    """
    from data.storage import db as db_module

    path = tmp_path / "legacy_live.db"
    db_module.Database(path)                 # 建好全量 schema
    raw = sqlite3.connect(path)
    raw.executescript("DROP TABLE portfolio_live_lists;\n" + _LEGACY_LIVE_LISTS_DDL)
    raw.execute(
        "INSERT INTO portfolio_live_lists (list_date, strategy_version_id, as_of)"
        " VALUES ('2026-01-05', 'v@1', '2026-01-05 14:00')"
    )
    raw.commit()
    raw.close()

    monkeypatch.setattr(
        db_module, "_LIVE_LISTS_STATEMENTS",
        db_module._LIVE_LISTS_STATEMENTS + ("THIS IS NOT VALID SQL",),
    )
    with pytest.raises(sqlite3.Error):
        db_module.Database(path)

    raw = sqlite3.connect(path)
    raw.row_factory = sqlite3.Row
    try:
        tables = {r["name"] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert "portfolio_live_lists" in tables, "迁移失败后原表必须仍在（整段回滚）"
        assert "portfolio_live_lists_old" not in tables, "不得留下 _old 残留"
        assert raw.execute(
            "SELECT COUNT(*) FROM portfolio_live_lists"
        ).fetchone()[0] == 1, "原有行丢失"
    finally:
        raw.close()
