"""P0-F：绝对性能、实际持仓与评估规格口径。"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.unit


def test_confirmed_style_metrics_can_still_be_below_potential():
    from research.performance import performance_grade

    grade = performance_grade(
        {"annual_return": 0.22, "sharpe": 0.92, "max_drawdown": -0.44},
        [{"date": "2023-01-01", "count": 10}], "portfolio_backtest@1",
    )
    assert grade == "below_potential"


def test_actual_21_positions_cannot_be_qualified_even_with_config_limit_10():
    from research.performance import performance_grade

    metrics = {"annual_return": 0.25, "sharpe": 1.2, "max_drawdown": -0.08}
    assert performance_grade(metrics, [10, 21], "portfolio_backtest@1") == "potential"
    assert performance_grade(metrics, [10, 19], "portfolio_backtest@1") == "excellent"
    assert performance_grade(
        {"annual_return": 0.16, "sharpe": 0.85, "max_drawdown": -0.18},
        [19], "portfolio_backtest@1",
    ) == "qualified"
    assert performance_grade(metrics, None, "portfolio_backtest@1") == "unknown"
    assert performance_grade(metrics, [], "portfolio_backtest@1") == "unknown"
    assert performance_grade(metrics, [1], "event_study@1") == "not_applicable"


def test_position_count_series_has_independent_zero_filled_nav_axis():
    from research.performance import position_count_series

    snapshots = [
        {"date": "2023-01-02", "symbol": f"S{i:02d}"} for i in range(21)
    ] + [{"date": "2023-01-04", "symbol": "S00"}]
    nav = [{"date": d} for d in ("2023-01-01", "2023-01-02", "2023-01-03", "2023-01-04")]
    series = position_count_series(snapshots, nav)
    assert [r["count"] for r in series] == [0, 21, 0, 1]
    assert max(r["count"] for r in series) == 21  # 不读取 slot_limit/max_positions 参数


def test_report_shows_positions_annual_return_and_exposure(test_db):
    from portfolio.reports import build_report

    nav = [
        {"date": "2023-01-02", "equity": 1_000_000, "exposure": 0.0},
        {"date": "2023-01-03", "equity": 1_010_000, "exposure": 0.5},
        {"date": "2023-01-04", "equity": 1_020_000, "exposure": 0.5},
    ]
    snapshots = [{"date": "2023-01-03", "symbol": f"S{i:02d}"} for i in range(21)]
    report = build_report(
        test_db, run_id="R-PERF", nav_rows=nav, fills=[], unfilled=[], gate_log=[],
        positions_snapshots=snapshots, slot_limit=None,
    )
    assert max(r["count"] for r in report["position_count_series"]) == 21
    assert report["actual_positions"]["max"] == 21
    assert "annual_return" in report["summary"]
    assert report["average_exposure"] == pytest.approx(1 / 3)


def test_primary_horizon_required_for_multi_horizon_event_and_bucket():
    from research.evaluations.bucket import resolve_primary_horizon as bucket_primary
    from research.evaluations.event import resolve_primary_horizon as event_primary

    assert bucket_primary({"horizons": [5, 20], "primary_horizon": 20}) == 20
    assert event_primary({"horizons": [5, 20], "primary_horizon": 20}) == 20
    with pytest.raises(ValueError, match="primary_horizon"):
        bucket_primary({"horizons": [5, 20]})
    with pytest.raises(ValueError, match="primary_horizon"):
        event_primary({"horizons": [5, 20]})
    assert event_primary({"horizons": [5]}) == 5


def test_spec_canonicalization_sorts_only_unordered_fields():
    from research.experiments import _canonical_spec

    assert _canonical_spec({"horizons": [5, 10, 20]}) == _canonical_spec(
        {"horizons": [20, 5, 10]}
    )
    assert _canonical_spec({"diff": ["A", "B"]}) != _canonical_spec({"diff": ["B", "A"]})
    assert _canonical_spec({"members": ["A", "B"]}) != _canonical_spec({"members": ["B", "A"]})
    assert _canonical_spec({"gates": ["A", "B"]}) != _canonical_spec({"gates": ["B", "A"]})
    assert _canonical_spec({"window": ["2023-01-01", "2023-02-01"]}) != _canonical_spec(
        {"window": ["2023-02-01", "2023-01-01"]}
    )


def test_creation_plateau_and_dsr_binding_are_explicit():
    from research.evaluations.backtest import plateau_status
    from research.verdict_rules import DEFAULT_RULES, dsr_gate_binding

    assert plateau_status(None, is_creation=True) == "not_run_creation"
    assert plateau_status(None, is_creation=False) == "not_applicable"
    assert plateau_status({"verdict": "unknown"}, is_creation=False) == "unknown"
    assert dsr_gate_binding(DEFAULT_RULES) is False


def test_conclusion_reports_found_qualified_and_excellent(test_db):
    from research.conclusion import build_conclusion_summary

    with test_db.connect() as conn:
        conn.execute("INSERT INTO research_sessions(session_id,kind) VALUES ('S1','ai')")
        conn.execute(
            """INSERT INTO research_topics(id,title,question,owner_session,created_by)
               VALUES ('T900','性能','找到优秀策略了吗','S1','ai')"""
        )
        conn.execute(
            """INSERT INTO research_experiments
               (id,title,owner_session,created_by,topic_id,evaluation_module,subject_key,
                spec_json,hypothesis,status,attempt_index)
               VALUES ('E9000','优秀','S1','ai','T900','portfolio_backtest@1','X','{}',
                       '验证绝对性能等级是否正确进入结论','verdicted',1)"""
        )
        conn.execute(
            """INSERT INTO research_verdicts
               (id,experiment_id,evidence_json,suggested_verdict,final_verdict)
               VALUES ('V9000','E9000',?,'confirmed','confirmed')""",
            (json.dumps({"performance_grade": "excellent"}),),
        )
    summary = build_conclusion_summary(test_db, "T900")
    assert summary["found_qualified"] is True
    assert summary["found_excellent"] is True

    with test_db.connect() as conn:
        conn.execute("INSERT INTO portfolio_strategies(id,name) VALUES ('LIB900','库内候选')")
        conn.execute(
            """INSERT INTO portfolio_strategy_versions
               (id,strategy_id,version,config_yaml,config_hash,experiment_id)
               VALUES ('LIB900@1','LIB900',1,'','HASH900','E9000')"""
        )
    from research.api import ResearchService

    service = ResearchService(test_db, registry=None)
    version = service.get_strategy_version("LIB900@1")
    assert version["performance_grade"] == "excellent"
    assert version["research_candidate"] is True
    assert version["production_ready"] is False


def test_confirmed_below_potential_conclusion_explicitly_finds_no_qualified(test_db):
    from research.conclusion import build_conclusion_summary

    evidence = {
        "performance_grade": "below_potential",
        "experiment_summary": {"annual_return": 0.22, "sharpe": 0.92, "max_drawdown": -0.44},
        "position_count_series": [{"date": "2023-01-02", "count": 10}],
    }
    with test_db.connect() as conn:
        conn.execute("INSERT INTO research_sessions(session_id,kind) VALUES ('S2','ai')")
        conn.execute("""INSERT INTO research_topics(id,title,question,owner_session,created_by)
                       VALUES ('T901','双轨','confirmed等于合格吗','S2','ai')""")
        conn.execute("""INSERT INTO research_experiments
                       (id,title,owner_session,created_by,topic_id,evaluation_module,subject_key,
                        spec_json,hypothesis,status,attempt_index)
                       VALUES ('E9001','双轨','S2','ai','T901','portfolio_backtest@1','Y','{}',
                               '统计confirmed不抵消绝对性能不足','verdicted',1)""")
        conn.execute("""INSERT INTO research_verdicts
                       (id,experiment_id,evidence_json,suggested_verdict,final_verdict)
                       VALUES ('V9001','E9001',?,'confirmed','confirmed')""",
                     (json.dumps(evidence),))
    summary = build_conclusion_summary(test_db, "T901")
    assert summary["verdict_counts"]["confirmed"] == 1
    assert summary["performance_grades"]["below_potential"] == 1
    assert summary["found_qualified"] is False and summary["found_excellent"] is False
    assert "未找到合格/优秀" in summary["performance_note"]
