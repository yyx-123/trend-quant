# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

A-share ETF trend-tracking system (single-user, self-hosted). FastAPI + Jinja2 frontend, APScheduler for the daily 16:30 data job, SQLite as the sole store, MCP server for external tool access.

## Common Commands

- **Run dev server:** `PYTHONPATH=src .venv/bin/python -m uvicorn app.main:app --reload`
- **Tests:** `.venv/bin/python -m pytest tests/ -q`
- **Deploy:** `sudo systemctl restart trend-quant.service` (unit at `/etc/systemd/system/trend-quant.service`, runs uvicorn from `/srv/trend-quant/.venv`)
- **Disable scheduler in dev:** `TREND_QUANT_DISABLE_SCHEDULER=1`

## Architecture

```
src/
├─ core/            Pure domain logic: indicators (unified indicator lib),
│                   trend (trend score), symbols, calendar, benchmarks,
│                   strategy_config, settings, jobs (daily 16:30 update), scheduler
├─ data/            Storage & feeds: db.py (SQLite), indicator_store (cache
│                   read facade), service (TickFlow), intraday_service
├─ services/        Application services: market_indicators, dashboard,
│                   instrument_jobs, instrument_admin, indicator_builder
├─ rule_backtest/   Rule-based backtesting: engine, condition_engine,
│                   value_resolver (full-series memoization), registry, loader, service
├─ app/             HTTP layer: main + routers (orchestration only)
└─ trend_mcp/       MCP thin adapter (7 tools, Bearer token channel auth)
```

Dependency direction: `app / trend_mcp → services → core / data`. Never import
router modules from services/core/data.

## Hard Invariants (do not violate)

1. **One implementation per concept.** Indicators/trend/symbols live in `core/`
   only. Never add a second implementation — adapt at the call site.
2. **Cache is an accelerator only.** Every indicator read goes through
   `data/indicator_store.get_series` with live-compute fallback. Fallback is permanent.
3. **Intraday rows are never persisted.** Realtime overlay rows (synthetic bar)
   are view-only; backtests and stop-loss use EOD data only.
   Exception (2026-09-12): weekly/monthly tables DO store the in-progress current
   period bar. It is a provisional row, not history — detect with
   `core.bars.is_period_bar_provisional(bar_day, period)` (API:
   `meta.last_bar_provisional`). It is refreshed by the 16:30 job and also every
   5 minutes during the session (`core.jobs.intraday_period_refresh_job`) so the
   weekly/monthly signal does not wait for the period to end.
   Daily bars keep the rule above unchanged: only written after the close by the
   16:30 job, synthetic intraday bar never persisted.
   See `docs/26-09-12-周月K/` §14/§15.
4. **Backtest results must stay bit-identical** when refactoring the engine —
   golden-master tests (`tests/unit/test_p13_memoized_golden.py`) are the gate.

## Key Modules

- `core/indicators.py` — the only indicator implementations (vectorized). `INDICATOR_FORMULA_VERSION`.
- `core/trend.py` — trend score: series is canonical, snapshot = last row. `TREND_FORMULA_VERSION`.
- `core/trend_phase.py` — multi-period trend phase: three-state discretization (daily ±5, weekly/monthly ±9) + run length in bars, assembled as the dashboard `trend_periods` bundle. Pure computation; data access + per-level aggregation live in `services/dashboard_common.build_period_phase_index`.
- `core/rolling_bars.py` — rolling-anchored weekly/monthly trend: bar k = the k-th trailing D-trading-day window ending today (weekly D=5, monthly D=22; whole series re-anchored daily, no in-period volume/TR ramp). Reuses the canonical trend formula with period-scaled windows only (weekly ATR8/ER4/vol8, monthly ATR6/ER3/vol6). Vectorized over (days × bars); equivalence with `calculate_trend_score_series` pinned by `tests/unit/test_rolling_bars.py`. State thresholds for research/signals: daily ±5, rolling weekly/monthly ±9 (since 2026-09-14, per the 2026-09-13 rolling-trend-calibration study, archived in `research/README.md`).
- `core/symbols.py` — symbol normalization (6-digit → .SS/.SZ, SH→SS).
- `data/indicator_store.py` — cache-first reads; `compute_intraday_row` for realtime overlay (exact recursion from cached state columns).
- `services/indicator_builder.py` — full-symbol cache rebuilds, param-set registry (hash of TREND_FORMULA_VERSION + normalized params), dividend detection + history re-pull, pre-rebuild `VACUUM INTO` backups to `data/backups/`.
- `data/storage/db.py` — all tables incl. `market_data_qfq/raw` (+ `_weekly`/`_monthly` vendor period bars, last bar may be the in-progress current period — see `core/bars.is_period_bar_provisional`), `market_data_qfq_*_fitted` (**dormant since 2026-09-16**: per-day in-progress bar snapshots, zero production consumers; daily-write hook removed, table/data/`refresh_fitted_period_bars` kept for manual backfill), `trend_rolling_daily` (per-day rolling-anchored weekly/monthly trend values from qfq daily bars; maintained by the daily-update hook — full rebuild on factor change, trailing rows upserted on raw append), `instrument_metadata` (sole instrument store), `rule_strategies`, `job_runs`, `app_config`, `indicator_daily`, `trend_daily`, `trend_param_sets`. WAL mode.

## 投研层（research layer：课题 → 实验 → 判定 → 关题）

- **操作手册（技能）：`.agents/skills/trend-quant-research/SKILL.md`** —— 开工三件事、工作流七步、五个评估模块的 spec 形状与成本预算、判定口径的误读清单、三条通道（MCP/CLI/文件）、看板与 JSON 接口、健康度自查、血泪清单。**开始任何投研工作前先读它。**
- 开工固定动作：① 读台账（`scripts/research_cli.py --db data/trend_quant.db topics` / `ledger`，或 MCP `research_search_ledger`——"先读台账再提假设"）；② 读最近已关课题的 `research/topics/<T0NN>_<标题>/TOPIC.md` + `RESEARCH_LOG.md`（结论与教训）；③ 查数据新鲜度与服务代码版本（`SKILL.md` §7）。
- 纪律：判定只按平台建议或**降格**（不可升格）；样本外（≥2025-01-01）**必须由人发 holdout token**；台账 append-only（`UPDATE/DELETE` 被触发器 ABORT，写操作走服务面）；`research/topics/` 被 `.gitignore` 忽略 → 结论副本写进 `docs/`。
- 历史结论在哪：台账 DB（`research_topics` / `research_experiments` / `research_verdicts`）+ `research/topics/` 文件 + `docs/26-09-26-首次投研任务-仓位管理/`；审查循环与外部复核记录在 `docs/26-09-23-投研基建开发/review/`。
- CLI 是 AI 的默认通道：加 `--new-ai-session <LABEL>` 或 `--session <id>`，**不要用缺省的 human-default**（治理动作按 human/AI 归属记账）。

## Configuration

- `config/app.yaml` — infra only (timezone, scheduler time, retry, TickFlow limits, logging).
- Strategy/indicator params — `app_config.strategy` row in DB, accessed via `core/strategy_config.get_strategy_config()` (code defaults as fallback/seed; 30s 进程内 TTL 缓存，写后调 `invalidate_strategy_config_cache()`).
- Instruments — `instrument_metadata` table (sole source; edited via `/instruments`).
- Secrets — `.env` (`TICKFLOW_API_KEY`、`TREND_MCP_TOKENS`；env 读取统一经 `core/env.py`，模板见 `.env.example`).

## 时区约定（P1-5，全仓统一东八区）

- 凡「交易日/会话语义」（交易日门控、数据新鲜度、盘中/盘后判定）一律
  `core.calendar.market_now()`（Asia/Shanghai 墙钟）；
- 凡「系统事件时间戳」（run_id、任务计时、session 过期）可 `datetime.now()`；
- 禁止再引入裸 `date.today()` 判定交易日。

## Testing Conventions

- pytest with markers; integration tests use tmp-path SQLite, never the real DB.
- Golden-master pattern: legacy algorithms frozen as reference copies inside tests
  (see `tests/unit/test_core_indicators.py`, `test_core_trend.py`, `test_p13_memoized_golden.py`).
