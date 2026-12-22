"""绝对性能评级；与相对基准 confirmed/rejected 判定完全分离。"""

from __future__ import annotations

import math

from portfolio.reports import position_count_series, position_count_stats

__all__ = [
    "performance_grade", "position_count_series", "position_count_stats",
]


def _counts(values) -> list[int] | None:
    if values is None:
        return None
    out = []
    for item in values:
        value = item.get("count") if isinstance(item, dict) else item
        if value is None:
            return None
        out.append(int(value))
    return out


def performance_grade(metrics, position_counts, evaluation_module: str) -> str:
    module = str(evaluation_module or "").split("@", 1)[0]
    if module in ("event_study", "bucket_analysis", "distribution"):
        return "not_applicable"
    if module not in ("portfolio_backtest", "head_to_head"):
        return "unknown"
    try:
        annual = float(metrics.get("annual_return"))
        sharpe = float(metrics.get("sharpe"))
        drawdown = float(metrics.get("max_drawdown"))
    except (TypeError, ValueError):
        return "unknown"
    if not all(math.isfinite(v) for v in (annual, sharpe, drawdown)):
        return "unknown"
    counts = _counts(position_counts)
    if counts is None:
        return "unknown"
    positions_ok = not counts or max(counts) < 20
    if (
        annual >= 0.20 and sharpe >= 1.0 and drawdown >= -0.10 and positions_ok
    ):
        return "excellent"
    if (
        annual >= 0.15 and sharpe >= 0.8 and drawdown >= -0.20 and positions_ok
    ):
        return "qualified"
    if annual >= 0.10 and sharpe >= 0.6 and drawdown >= -0.25:
        return "potential"
    return "below_potential"


def grade_from_evidence(evidence: dict, evaluation_module: str) -> str:
    """策略库读取派生：优先已存等级，旧证据可再由核心指标和持仓重建。"""
    existing = evidence.get("performance_grade")
    if existing:
        return str(existing)
    metrics = evidence.get("experiment_summary") or evidence.get("summary") or {}
    counts = evidence.get("position_count_series")
    return performance_grade(metrics, counts, evaluation_module)


def decorate_strategy_version(db, version: dict | None) -> dict | None:
    """ResearchService 读取策略库时注入派生；不把 research_candidate 当生产发布。"""
    if version is None:
        return None
    out = dict(version)
    experiment_id = out.get("experiment_id")
    out["research_candidate"] = bool(experiment_id)
    out["production_ready"] = False
    out["performance_grade"] = "unknown"
    if not experiment_id:
        return out
    from research import lifecycle, verdict

    experiment = lifecycle.get_experiment(db, experiment_id)
    if experiment is None:
        return out
    latest = verdict.canonical_verdict(verdict.list_verdicts(db, experiment_id))
    if latest is None:
        return out
    out["performance_grade"] = grade_from_evidence(
        latest.get("evidence") or {}, experiment["evaluation_module"]
    )
    return out
