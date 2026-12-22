"""Research SQLite 与只读 market_db 的端到端传递测试。"""

from __future__ import annotations

import pandas as pd

from data.storage.db import Database
from portfolio.registry import fresh_registry
from portfolio.slots import register_builtin_modules
from research import experiments, sessions, topics
from research.pipeline import run_experiment
from research.worker import ResearchWorker


def _market(path):
    db = Database(path, schema_profile="market_snapshot")
    days = pd.bdate_range("2023-01-02", periods=260)
    close = pd.Series([10 + i * 0.01 for i in range(len(days))])
    frame = pd.DataFrame({
        "time": days, "open": close, "high": close + 0.1, "low": close - 0.1,
        "close": close, "volume": 2_000_000, "amount": close * 2_000_000,
    })
    db.save_market_data("AAA001.SS", frame, price_mode="qfq")
    db.save_market_data("AAA001.SS", frame, price_mode="raw")
    db.save_instrument_metadata([{
        "symbol": "AAA001.SS", "name": "测试标的", "enabled": 1, "asset_type": "etf",
    }])
    return Database(path, schema_profile="market_snapshot", readonly=True)


def test_pipeline_distribution_uses_market_db_and_writes_only_research(tmp_path):
    research = Database(tmp_path / "research.db", schema_profile="research")
    market = _market(tmp_path / "market.db")
    registry = fresh_registry()
    register_builtin_modules(registry)
    session = sessions.get_or_create_default_human_session(research)
    topic = topics.create_topic(
        research, session_id=session["session_id"], title="双库", question="验证行情透传"
    )
    exp = experiments.propose_experiment(
        research, session_id=session["session_id"], title="分布双库",
        topic_id=topic["id"], evaluation_module="distribution@1",
        spec={"metric": "atr_pct", "universe": ["AAA001.SS"],
              "window": ["2023-03-01", "2023-12-29"]},
        hypothesis="研究库与行情库可以独立运行", registry=registry,
    )
    result = run_experiment(
        research, exp["id"], registry=registry, market_db=market
    )
    assert result["suggested_verdict"] == "inconclusive"
    with research.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM gateway_audit").fetchone()[0] >= 1


def test_worker_passes_its_explicit_market_db_to_pipeline(monkeypatch):
    market = object()
    research = object()
    worker = ResearchWorker(research, market_db=market, registry=object())
    captured = {}

    def fake_run(db, experiment_id, *, registry, market_db=None):
        captured.update(db=db, experiment_id=experiment_id, market_db=market_db)
        return {}

    monkeypatch.setattr("research.worker.run_experiment", fake_run)
    worker._run_one("E0001", "human-default")
    assert captured == {"db": research, "experiment_id": "E0001", "market_db": market}


def _experiment(research, registry, session, topic, module, spec, title):
    return experiments.propose_experiment(
        research, session_id=session["session_id"], title=title,
        topic_id=topic["id"], evaluation_module=module, spec=spec,
        hypothesis=title + " 的双库行为验证", registry=registry,
    )


def test_event_bucket_and_service_recompute_use_dual_databases(tmp_path):
    research = Database(tmp_path / "research.db", schema_profile="research")
    market = _market(tmp_path / "market.db")
    registry = fresh_registry()
    register_builtin_modules(registry)
    session = sessions.get_or_create_default_human_session(research)
    topic = topics.create_topic(
        research, session_id=session["session_id"], title="双库评估", question="覆盖评估模块"
    )
    event = _experiment(
        research, registry, session, topic, "event_study@1",
        {"event": "ma_cross@1(n=20)", "universe": ["AAA001.SS"],
         "horizons": [5], "expect": "positive"}, "事件双库",
    )
    event_result = run_experiment(research, event["id"], registry=registry, market_db=market)
    assert "suggested_verdict" in event_result

    from research import verdict

    verdict.confirm_verdict(
        research, experiment_id=event["id"],
        final_verdict=event_result["suggested_verdict"], reasoning="双库事件定论",
        session_id=session["session_id"],
    )
    from research.recompute import recompute_campaign

    recomputed = recompute_campaign(
        research, old_module_ref="ma_cross@1", new_module_ref="ma_cross@1",
        registry=registry, market_db=market, session_id=session["session_id"],
        topics_dir=tmp_path / "topics",
    )
    assert recomputed["recomputed"][0]["id"] == event["id"]

    bucket = _experiment(
        research, registry, session, topic, "bucket_analysis@1",
        {"signal_module": "ma_cross@1(n=20)", "feature": "atr_pct",
         "buckets": 2, "horizons": [5], "universe": ["AAA001.SS"]}, "分桶双库",
    )
    bucket_result = run_experiment(research, bucket["id"], registry=registry, market_db=market)
    assert "suggested_verdict" in bucket_result
    with research.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM gateway_audit").fetchone()[0] >= 3


def test_head_to_head_and_build_report_use_separate_market_database(tmp_path):
    research = Database(tmp_path / "research.db", schema_profile="research")
    market = _market(tmp_path / "market.db")
    registry = fresh_registry()
    register_builtin_modules(registry)
    session = sessions.get_or_create_default_human_session(research)
    topic = topics.create_topic(
        research, session_id=session["session_id"], title="对拍双库", question="验证两腿"
    )
    from portfolio import library

    versions = []
    for line, slip in (("dual-a", 0.0), ("dual-b", 0.001)):
        library.ensure_strategy(research, line)
        versions.append(library.add_version_yaml(research, line, f"""
name: {line}
universe: {{module: static_list@1, params: {{symbols: [AAA001.SS]}}}}
signal: {{module: always_entry@1, params: {{}}}}
rank: {{module: by_freshness@1, params: {{}}}}
sizing: {{module: all_in@1, params: {{}}}}
portfolio_risk: []
position_risk: {{module: none@1, params: {{}}}}
execution: {{module: tail_session@1, params: {{slippage_base: {slip}, slippage_tail: 0.0}}}}
""", registry)["id"])
    exp = _experiment(
        research, registry, session, topic, "head_to_head@1",
            {"base": versions[0], "ref": versions[1],
             "window": ["2023-03-01", "2023-12-29"],
             "universe_provenance": "legacy_replay",
             "universe_reason": "复现测试已冻结的显式单标的对拍基线"}, "对拍双库",
    )
    result = run_experiment(research, exp["id"], registry=registry, market_db=market)
    assert "suggested_verdict" in result
    with research.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM engine_runs").fetchone()[0] == 2

    from portfolio.reports import build_report

    nav = [{"date": f"2023-03-{day:02d}", "equity": 1_000_000 + day}
           for day in range(1, 21)]
    report = build_report(
        research, market_db=market, run_id="report-dual", nav_rows=nav,
        fills=[], unfilled=[], gate_log=[], slot_limit=3,
        positions_snapshots=[{"symbol": "AAA001.SS", "date": "2023-03-20"}],
    )
    assert report["concentration_series"][0]["counts"]
