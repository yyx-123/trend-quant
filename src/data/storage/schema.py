"""数据库表所有权与 Schema Profile 的唯一定义。

DDL 仍由 data.storage.db 的 canonical legacy 脚本产生；这里只声明所有权，
避免为不同应用复制第二套表结构。
"""

from __future__ import annotations

SCHEMA_CORE = frozenset({
    "market_data_raw", "market_data_qfq",
    "market_data_raw_weekly", "market_data_qfq_weekly",
    "market_data_raw_monthly", "market_data_qfq_monthly",
    "market_data_qfq_weekly_fitted", "market_data_qfq_monthly_fitted",
    "trend_rolling_daily", "ex_factors", "instrument_metadata", "stock_st_daily",
    "instrument_categories", "stock_industry", "etf_constituents",
    "stock_category_archive", "job_runs", "data_versions", "app_config",
    "dashboard_snapshot", "trend_param_sets", "indicator_daily", "trend_daily",
})

_ENGINE_TABLES = frozenset({
    "engine_runs", "engine_orders", "engine_fills", "engine_unfilled",
    "engine_positions", "engine_daily_nav", "gateway_audit",
})
_STRATEGY_TABLES = frozenset({"portfolio_strategies", "portfolio_strategy_versions"})

SCHEMA_PRODUCTION = SCHEMA_CORE | _ENGINE_TABLES | _STRATEGY_TABLES | frozenset({
    "rule_strategies", "users", "manual_trades", "sessions",
    "batch_backtest_runs", "batch_backtest_cells", "batch_backtest_symbol_features",
    "portfolio_live_lists",
})

SCHEMA_RESEARCH = _ENGINE_TABLES | _STRATEGY_TABLES | frozenset({
    "app_config", "research_sessions", "research_id_seq", "research_topics",
    "research_experiments", "research_runs", "research_verdicts",
    "research_charters", "research_batch_protocols", "research_protocol_cells",
    "research_experiment_protocol_links", "research_reviews", "research_legacy_links",
    "holdout_tokens", "module_drafts",
})

# 表存在与数据复制白名单是两件事：ex_factors/indicator_daily 即使为空也必须
# 存在，否则 tradability 与 indicator live fallback 会在读取阶段报错。
SCHEMA_MARKET_SNAPSHOT = frozenset({
    "market_data_raw", "market_data_qfq",
    "market_data_raw_weekly", "market_data_qfq_weekly",
    "market_data_raw_monthly", "market_data_qfq_monthly",
    "trend_rolling_daily", "ex_factors", "instrument_metadata", "stock_st_daily",
    "instrument_categories", "stock_industry", "etf_constituents",
    "data_versions", "app_config", "trend_param_sets", "indicator_daily",
    "trend_daily",
})

_PROFILES = {
    "core": SCHEMA_CORE,
    "production": SCHEMA_PRODUCTION,
    "research": SCHEMA_RESEARCH,
    "market_snapshot": SCHEMA_MARKET_SNAPSHOT,
}


def tables_for_profile(profile: str) -> frozenset[str] | None:
    """legacy 返回 None（保留全量历史行为），其余返回精确表集。"""
    if profile == "legacy":
        return None
    try:
        return _PROFILES[profile]
    except KeyError as exc:
        raise ValueError(f"unknown schema_profile: {profile}") from exc
