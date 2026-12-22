"""一期股票/ETF 扩容：标的同步、ETF 筛选与激活。"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from core import env
from core.paths import data_dir
from core.symbols import from_vendor_symbol
from data.storage.db import get_db

DEFAULT_ETF_MIN_AMOUNT20 = 50_000_000
DEFAULT_ETF_MIN_LISTING_DAYS = 120
DEFAULT_ETF_MIN_TRADED_DAYS20 = 15
UNMAINTAINED_EXCLUSIONS_CONFIG = "market.unmaintained_exclusions"


def import_st_coverage_manifest(*, db, coverage: dict, positive_days: list[dict]) -> dict:
    """显式导入完整覆盖清单与 ST 正例；不得从正例表反推非 ST 覆盖。"""
    required = {"coverage_start", "coverage_end", "known_at", "source", "data_version"}
    missing = sorted(key for key in required if not coverage.get(key))
    if missing:
        raise ValueError(f"ST coverage manifest missing: {missing}")
    db.save_stock_st_coverage(coverage)
    normalized_days = [
        {
            **day, "symbol": coverage["symbol"],
            "source": day.get("source") or coverage["source"],
            "data_version": int(day.get("data_version") or coverage["data_version"]),
        }
        for day in positive_days
    ]
    db.save_stock_st_days(normalized_days)
    return {"symbol": coverage["symbol"], "positive_days": len(normalized_days), "status": "imported"}


@dataclass(frozen=True)
class SymbolGroups:
    current_stocks: set[str]
    expired_stocks: set[str]
    etfs: set[str]


def _normalize_hs_symbols(symbols) -> set[str]:
    out = set()
    for raw in symbols or []:
        text = str(raw or "").strip().upper()
        if not text or text.endswith(".BJ"):
            continue
        normalized = from_vendor_symbol(text)
        if normalized.endswith((".SS", ".SZ")):
            out.add(normalized)
    return out


def normalize_symbol_groups(current_stocks, expired_stocks, etfs) -> SymbolGroups:
    current = _normalize_hs_symbols(current_stocks)
    expired = _normalize_hs_symbols(expired_stocks) - current
    return SymbolGroups(current, expired, _normalize_hs_symbols(etfs))


def select_etf_symbols(
    records: list[dict],
    history_by_symbol: dict[str, pd.DataFrame],
    *,
    as_of: date,
    min_amount20: float = DEFAULT_ETF_MIN_AMOUNT20,
    min_listing_days: int = DEFAULT_ETF_MIN_LISTING_DAYS,
    min_traded_days20: int = DEFAULT_ETF_MIN_TRADED_DAYS20,
) -> tuple[set[str], list[dict]]:
    """现有 enabled ETF 永远保留；新 ETF 只按可验证的时长/流动性筛选。"""
    selected: set[str] = set()
    report: list[dict] = []
    for row in sorted(records, key=lambda item: str(item.get("symbol") or "")):
        symbol = str(row.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        existing_enabled = bool(row.get("enabled", 0))
        listing_date = pd.to_datetime(row.get("start_date"), errors="coerce")
        listing_age = None if pd.isna(listing_date) else int((as_of - listing_date.date()).days)
        frame = history_by_symbol.get(symbol)
        if frame is None or frame.empty:
            tail = pd.DataFrame()
        else:
            tail = frame.tail(20)
        amounts = (
            pd.to_numeric(tail["amount"], errors="coerce")
            if len(tail) and "amount" in tail.columns
            else pd.Series(dtype=float)
        )
        amount20 = float(amounts.mean()) if len(amounts) and amounts.notna().any() else 0.0
        traded_days20 = int((amounts.fillna(0) > 0).sum()) if len(amounts) else 0
        reason = ""
        is_selected = False
        if existing_enabled:
            is_selected = True
            reason = "existing_enabled"
        elif listing_age is None or listing_age < min_listing_days:
            reason = "listing_age_below_threshold"
        elif len(tail) < 20:
            reason = "insufficient_history"
        elif traded_days20 < min_traded_days20:
            reason = "trading_days_below_threshold"
        elif amount20 < min_amount20:
            reason = "amount20_below_threshold"
        else:
            is_selected = True
            reason = "selected_liquidity"
        if is_selected:
            selected.add(symbol)
        report.append({
            "symbol": symbol,
            "selected": is_selected,
            "reason": reason,
            "existing_enabled": existing_enabled,
            "listing_age_days": listing_age,
            "history_rows": len(tail),
            "traded_days20": traded_days20,
            "amount20_mean": amount20,
        })
    return selected, report


def _instrument_batches(client, symbols: list[str], batch_size: int = 500) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for offset in range(0, len(symbols), batch_size):
        chunk = symbols[offset : offset + batch_size]
        if not chunk:
            continue
        rows = client.instruments.batch(symbols=chunk)
        if isinstance(rows, dict):
            rows = rows.get("data", rows.get("items", []))
        for row in rows or []:
            if isinstance(row, dict) and row.get("symbol"):
                out[str(row["symbol"]).upper()] = row
    return out


def sync_market_universe(*, client=None, db=None, output_path: str | Path | None = None) -> dict:
    """同步 TF 三池；新增标的先 enabled=0，存量 enabled 保持不变。"""
    db = db or get_db()
    owned_client = client is None
    if client is None:
        from tickflow import TickFlow
        client = TickFlow(
            api_key=env.tickflow_api_key(),
            base_url=env.tickflow_base_url("https://api.tickflow.org"),
        )
    try:
        groups = normalize_symbol_groups(
           client.universes.get("CN_Equity_A").get("symbols", []),
           client.universes.get("CN_Equity_A_Expired").get("symbols", []),
           client.universes.get("CN_ETF").get("symbols", []),
       )
        excluded = set(((db.get_config(UNMAINTAINED_EXCLUSIONS_CONFIG) or {}).get("symbols") or {}).keys())
        excluded_seen = (groups.current_stocks | groups.expired_stocks | groups.etfs) & excluded
        groups = SymbolGroups(
            groups.current_stocks - excluded,
            groups.expired_stocks - excluded,
            groups.etfs - excluded,
        )
        raw_symbols = sorted(groups.current_stocks | groups.expired_stocks | groups.etfs)
        # 项目代码转回供应商后缀，但保留北交所排除结果。
        from core.symbols import to_vendor_symbol
        raw_to_project = {to_vendor_symbol(symbol): symbol for symbol in raw_symbols}
        details = _instrument_batches(client, sorted(raw_to_project))
        existing = db.get_instrument_metadata_map()
        records = []
        missing_details = []
        for raw_symbol, symbol in sorted(raw_to_project.items(), key=lambda item: item[1]):
            item = details.get(raw_symbol)
            if item is None:
                missing_details.append(symbol)
                item = {}
            ext = item.get("ext") if isinstance(item.get("ext"), dict) else {}
            old = existing.get(symbol) or {}
            list_status = "D" if symbol in groups.expired_stocks else "L"
            asset_type = "etf" if symbol in groups.etfs else "stock"
            records.append({
                "symbol": symbol,
                "name": str(item.get("name") or old.get("name") or "").strip(),
                "category_l1": old.get("category_l1") or "ETF" if asset_type == "etf" else old.get("category_l1") or "股票",
                "category_l2": old.get("category_l2") or "",
                "category_l3": old.get("category_l3") or "",
                "factor_tags": old.get("factor_tags") or "[]",
                "region_tag": old.get("region_tag") or "",
                "priority_l1": old.get("priority_l1"),
                "priority_l2": old.get("priority_l2"),
                "priority_l3": old.get("priority_l3"),
                "sort_order": old.get("sort_order"),
                "source": old.get("source") or "tickflow_universe_expansion",
                "enabled": int(old.get("enabled", 0)) if old else 0,
                "stop_atr_mul": old.get("stop_atr_mul"),
                "risk_budget_pct": old.get("risk_budget_pct"),
                "asset_type": asset_type,
                "start_date": ext.get("listing_date") or old.get("start_date"),
                "delist_date": ext.get("delisting_date") or ext.get("delist_date") or old.get("delist_date"),
                "known_at": ext.get("known_at") or old.get("known_at"),
                "list_status": list_status,
            })
        written = db.save_instrument_metadata(records)
        report = {
            "generated_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
            "counts": {
                "current_stocks_hs": len(groups.current_stocks),
                "expired_stocks_hs_after_overlap": len(groups.expired_stocks),
                "current_etfs": len(groups.etfs),
                "total_unique": len(raw_symbols),
                "metadata_written": written,
               "missing_instrument_details": len(missing_details),
                "unmaintained_exclusions_skipped": len(excluded_seen),
            },
            "missing_instrument_details": missing_details,
            "existing_enabled_etfs": sorted(
                symbol for symbol, row in existing.items()
                if row.get("asset_type") == "etf" and row.get("enabled")
            ),
            "new_symbols_disabled": sorted(
                row["symbol"] for row in records if row["symbol"] not in existing
            ),
        }
        path = Path(output_path) if output_path else data_dir() / "ops" / "market_expansion" / "universe_manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report
    finally:
        if owned_client:
            client.close()


def screen_current_etfs(
    data_service,
    *,
    db=None,
    end_date: date,
    batch_size: int = 100,
    progress_callback: Callable[[dict], None] | None = None,
    output_path: str | Path | None = None,
) -> dict:
    """只读 TF 短窗口 + 本地历史筛选；不写入行情。"""
    db = db or get_db()
    records = [
        dict(row) for row in db.list_instrument_metadata()
        if str(row.get("asset_type") or "").lower() == "etf"
    ]
    symbols = sorted(row["symbol"] for row in records)
    lookback_start = end_date - timedelta(days=180)
    history = db.load_market_data_window_many(
        symbols, start=lookback_start, end=end_date, price_mode="raw", period="1d"
    )
    # 本地近 20 行不足的标的才向 TF 请求；已有完整本地历史不重复拉。
    pending = [symbol for symbol in symbols if len(history.get(symbol, pd.DataFrame()).tail(20)) < 20]
    completed = 0
    for offset in range(0, len(pending), batch_size):
        chunk = pending[offset : offset + batch_size]
        data, errors = data_service.fetch_daily_histories(
            chunk, lookback_start, end_date, adjust="none",
            batch_size=batch_size, request_interval_seconds=0,
        )
        for symbol in chunk:
            if symbol in data and data[symbol] is not None and not data[symbol].empty:
                history[symbol] = data[symbol]
            completed += 1
            if progress_callback:
                progress_callback({
                    "completed": completed, "total": len(pending),
                    "current_symbol": symbol, "errors": len(errors),
                })
    selected, rows = select_etf_symbols(records, history, as_of=end_date)
    report = {
        "generated_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        "as_of": end_date.isoformat(),
        "rule": {
            "min_amount20": DEFAULT_ETF_MIN_AMOUNT20,
            "min_listing_days": DEFAULT_ETF_MIN_LISTING_DAYS,
            "min_traded_days20": DEFAULT_ETF_MIN_TRADED_DAYS20,
            "existing_enabled_preserved": True,
            "same_index_dedup": "deferred_until_reliable_index_code",
        },
        "total_etfs": len(records),
        "selected_total": len(selected),
        "selected_new": len([row for row in rows if row["selected"] and not row["existing_enabled"]]),
        "selected_existing": len([row for row in rows if row["selected"] and row["existing_enabled"]]),
        "selected_symbols": sorted(selected),
        "rows": rows,
    }
    path = Path(output_path) if output_path else data_dir() / "ops" / "market_expansion" / "etf_screening_latest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def activate_market_universe(
    *,
    db=None,
    selected_etfs: set[str],
    backfilled_symbols: set[str],
    coverage_start: date = date(2012, 1, 1),
) -> dict:
    """只启用已成功回填的新标的；已有 enabled 标的不降级。"""
    db = db or get_db()
    summaries = db.get_market_data_summary_many(
        [row["symbol"] for row in db.list_instrument_metadata()], price_mode="raw", period="1d"
    )
    activated = []
    pending = []
    records = db.list_instrument_metadata()
    for old in records:
        symbol = old["symbol"]
        enabled = int(old.get("enabled", 0))
        if not enabled and symbol in backfilled_symbols:
            status = str(old.get("list_status") or "L").upper()
            asset_type = str(old.get("asset_type") or "").lower()
            raw_end = str((summaries.get(symbol) or {}).get("end") or "")[:10]
            eligible = False
            if status == "D":
                eligible = bool(raw_end) and raw_end >= coverage_start.isoformat()
                if raw_end and not old.get("delist_date"):
                    old["delist_date"] = raw_end
            elif asset_type == "stock":
                eligible = True
            elif asset_type == "etf":
                eligible = symbol in selected_etfs
            enabled = 1 if eligible else 0
        if enabled:
            activated.append(symbol)
        elif symbol in backfilled_symbols:
            pending.append(symbol)
        old["enabled"] = enabled
    db.save_instrument_metadata(records)
    return {"activated_total": len(activated), "newly_disabled_or_pending": sorted(pending)}


def purge_unmaintained_instruments(
    *,
    db=None,
    dry_run: bool = True,
    report_path: str | Path | None = None,
) -> dict:
    """仅删除本期明确不再维护的标的；保留策略、回测与任务历史。"""
    db = db or get_db()
    with db.connect() as conn:
        etf_targets = [
            row[0] for row in conn.execute(
                """SELECT m.symbol FROM instrument_metadata m
                   WHERE m.asset_type='etf' AND m.enabled=0
                     AND m.source='tickflow_universe_expansion'
                     AND NOT EXISTS(SELECT 1 FROM market_data_raw d WHERE d.symbol=m.symbol)
                     AND NOT EXISTS(SELECT 1 FROM market_data_qfq d WHERE d.symbol=m.symbol)"""
            )
        ]
        expired_targets = [
            row[0] for row in conn.execute(
                """SELECT m.symbol FROM instrument_metadata m
                   WHERE m.asset_type='stock' AND m.enabled=0 AND m.list_status='D'
                     AND NOT EXISTS(SELECT 1 FROM market_data_raw d WHERE d.symbol=m.symbol)
                     AND NOT EXISTS(SELECT 1 FROM market_data_qfq d WHERE d.symbol=m.symbol)"""
            )
        ]
    special = {"551030.SS", "301639.SZ"}
    current_301639 = db.get_instrument_metadata("301639.SZ")
    if current_301639 and current_301639.get("enabled"):
        raise RuntimeError("301639.SZ 已启用，拒绝按待上市占位标的删除")
    reasons = {symbol: "disabled_etf_without_history" for symbol in etf_targets}
    reasons.update({symbol: "expired_stock_without_history" for symbol in expired_targets})
    reasons.update({symbol: "explicitly_unmaintained" for symbol in special})
    targets = sorted(reasons)
    table_columns = {
        "market_data_raw": "symbol", "market_data_qfq": "symbol",
        "market_data_raw_weekly": "symbol", "market_data_qfq_weekly": "symbol",
        "market_data_raw_monthly": "symbol", "market_data_qfq_monthly": "symbol",
        "ex_factors": "symbol", "trend_daily": "symbol", "indicator_daily": "symbol",
        "trend_rolling_daily": "symbol", "instrument_metadata": "symbol",
        "stock_industry": "symbol",
        "etf_constituents": "etf_symbol",
    }
    affected = {table: 0 for table in table_columns}
    affected["data_versions"] = 0

    def apply_chunk(conn, table: str, column: str, symbols: list[str]):
        if not symbols:
            return
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            return
        placeholders = ",".join("?" for _ in symbols)
        if dry_run:
            count = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} IN ({placeholders})", symbols,
            ).fetchone()[0]
            affected[table] += int(count)
        else:
            cursor = conn.execute(f"DELETE FROM {table} WHERE {column} IN ({placeholders})", symbols)
            affected[table] += max(0, int(cursor.rowcount))

    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for table, column in table_columns.items():
            for offset in range(0, len(targets), 500):
                apply_chunk(conn, table, column, targets[offset : offset + 500])
        for symbol in targets:
            pattern = "%:" + symbol
            if dry_run:
                affected["data_versions"] += int(conn.execute(
                    "SELECT COUNT(*) FROM data_versions WHERE name LIKE ?", (pattern,),
                ).fetchone()[0])
            else:
                affected["data_versions"] += max(0, conn.execute(
                    "DELETE FROM data_versions WHERE name LIKE ?", (pattern,),
                ).rowcount)
    if not dry_run:
        config = db.get_config(UNMAINTAINED_EXCLUSIONS_CONFIG) or {}
        configured = dict(config.get("symbols") or {})
        configured.update(reasons)
        db.set_config(UNMAINTAINED_EXCLUSIONS_CONFIG, {
            "symbols": configured,
            "updated_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        })
    result = {
        "dry_run": dry_run,
        "groups": {
            "disabled_etf_without_history": len(etf_targets),
            "expired_stock_without_history": len(expired_targets),
            "special_symbols": len(special),
            "total_symbols": len(targets),
        },
        "deleted_metadata": affected.get("instrument_metadata", 0),
        "affected_rows": affected,
        "symbols": targets,
        "exclusion_config": UNMAINTAINED_EXCLUSIONS_CONFIG,
    }
    path = Path(report_path) if report_path else data_dir() / "ops" / "market_expansion" / ("purge_preview.json" if dry_run else "purge_applied.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
