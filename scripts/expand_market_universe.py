"""一期沪深股票与当前 ETF 扩容执行入口。"""

from __future__ import annotations

import argparse
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

from core.calendar import is_trading_day, market_now
from core.paths import data_dir, dotenv_path


class ProgressReporter:
    def __init__(self, path: Path):
        self.path = path
        self.started_monotonic = time.monotonic()
        self.started_at = datetime.now().isoformat()
        self.events: list[tuple[float, int]] = []
        self.state = {"status": "running", "started_at": self.started_at}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.write()

    def write(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def start(self, stage: str, total: int = 0, message: str = ""):
        self.stage_started = time.monotonic()
        self.events = []
        self.state.update({
            "status": "running", "stage": stage, "total": int(total),
            "completed": 0, "success": 0, "failed": 0, "rows_written": 0,
            "current_symbol": None, "message": message, "error": None,
        })
        self._rates()
        self.write()

    def update(self, completed: int, *, current_symbol=None, success=None, failed=None, rows=0, message=None, total=None):
        now = time.monotonic()
        self.events.append((now, int(completed)))
        self.events = [value for value in self.events if now - value[0] <= 900]
        self.state["completed"] = max(0, int(completed))
        if total is not None:
            self.state["total"] = max(0, int(total))
        self.state["current_symbol"] = current_symbol
        if success is not None:
            self.state["success"] = int(success)
        if failed is not None:
            self.state["failed"] = int(failed)
        self.state["rows_written"] = max(0, int(rows))
        if message is not None:
            self.state["message"] = message
        self._rates()
        self.write()

    def _rates(self):
        now = time.monotonic()
        elapsed = max(0.001, now - getattr(self, "stage_started", self.started_monotonic))
        completed = int(self.state.get("completed", 0))
        total = int(self.state.get("total", 0))
        overall_rate = completed / elapsed * 60
        recent_rate = 0.0
        if len(self.events) >= 2:
            first_time, first_completed = self.events[0]
            last_time, last_completed = self.events[-1]
            if last_time > first_time:
                recent_rate = (last_completed - first_completed) / (last_time - first_time) * 60
        rate = recent_rate if len(self.events) >= 2 else overall_rate
        remaining = max(0, total - completed)
        self.state["elapsed_seconds"] = round(elapsed, 1)
        self.state["rate_per_minute"] = round(rate, 2)
        self.state["remaining"] = remaining
        self.state["eta_minutes"] = round(remaining / rate, 1) if rate > 0 else None
        self.state["updated_at"] = datetime.now().isoformat()

    def finish(self, message: str = "完成"):
        self.state.update({"status": "completed", "message": message, "eta_minutes": 0, "remaining": 0})
        if self.state.get("stage") == "done":
            self.state["rate_per_minute"] = 0
            self.state["elapsed_seconds"] = 0
        else:
            self._rates()
        self.write()

    def fail(self, error: Exception):
        self.state.update({"status": "failed", "error": str(error), "message": "任务失败"})
        self._rates()
        self.write()


def _latest_trading_day() -> date:
    value = market_now().date()
    while not is_trading_day(value):
        value -= timedelta(days=1)
    return value


def _chunks(values: list[str], size: int):
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def run_all(args) -> dict:
    load_dotenv(dotenv_path())
    from data.storage.db import init_db
    from data.service import get_data_service
    from services.indicator_builder import rebuild_all
    from services.market_expansion import (
        activate_market_universe, screen_current_etfs, sync_market_universe,
    )

    db = init_db()
    service = get_data_service()
    progress = ProgressReporter(data_dir() / "ops" / "market_expansion_progress.json")
    end_date = _latest_trading_day()
    try:
        progress.start("universe", 3, "同步当前沪深股票、退市沪深股票和当前 ETF")
        universe = sync_market_universe(db=db)
        progress.finish(f"标的同步完成：{universe['counts']}")

        progress.start("etf_screen", 0, "读取 ETF 短窗口并执行流动性筛选")
        screening = screen_current_etfs(
            service, db=db, end_date=end_date, batch_size=50,
            progress_callback=lambda event: progress.update(
                event["completed"], current_symbol=event.get("current_symbol"), failed=event.get("errors"),
                message="ETF 短窗口流动性筛选", total=event.get("total"),
            ),
        )
        progress.finish(f"ETF 筛选完成：{screening['selected_total']}/{screening['total_etfs']}")

        selected_etfs = set(screening["selected_symbols"])
        records = db.list_instrument_metadata()
        symbols = sorted(
            row["symbol"] for row in records
            if row.get("asset_type") == "stock" or row["symbol"] in selected_etfs
        )
        if args.limit:
            preferred = ["300104.SZ", "600145.SS", "300372.SZ", "000418.SZ", "510300.SS", "518880.SS", "511380.SS"]
            ordered = [s for s in preferred if s in symbols] + [s for s in symbols if s not in preferred]
            symbols = ordered[: args.limit]
        items = [{"symbol": symbol, "start_date": date(2011, 1, 1)} for symbol in symbols]
        reporter = progress
        reporter.state["universe"] = universe["counts"]
        reporter.state["etf_screening"] = {
            "total": screening["total_etfs"], "selected": screening["selected_total"]
        }
        reporter.write()

        def backfill_progress(event):
            name = event.get("event")
            if name == "attempt_start":
                if reporter.state.get("stage") != "raw_daily":
                    reporter.start("raw_daily", event.get("total", len(symbols)), "批量写入 raw 日 K")
            elif name == "rematerialize_start":
                reporter.start("qfq_daily", event.get("total", len(symbols)), "本地生成前复权日 K")
            elif name == "request_start":
                reporter.state["message"] = f"raw 批次 {event.get('chunk_index')}/{event.get('chunk_total')}"
                reporter.write()
            elif name == "item_done":
                if reporter.state.get("stage") == "raw_daily" and event.get("finished") == event.get("total"):
                    reporter.start("ex_factors", 0, "raw 已完成；批量同步除权因子（该接口暂无逐批进度）")
                    return
                reporter.update(
                    event.get("finished", reporter.state.get("completed", 0)),
                    current_symbol=event.get("symbol"),
                )
            elif name == "retry_sleep":
                reporter.state["message"] = f"失败重试等待 {event.get('wait_seconds')} 秒"
                reporter.write()

        results = service.backfill_daily_histories(
            items=items, end_date=end_date, adjust="qfq", batch_size=50,
            max_retries=3, request_interval_seconds=0, progress_callback=backfill_progress,
        )
        success_symbols = sorted(
            payload["result"]["symbol"] for payload in results
            if payload.get("ok") and int(payload["result"].get("rows_after") or 0) > 0
        )
        failed = [payload for payload in results if not payload.get("ok")]

        reporter.start("rolling_trend", len(success_symbols), "生成滚动周/月趋势")
        rolling_failed = 0
        for index, symbol in enumerate(success_symbols, start=1):
            try:
                service.refresh_rolling_trend(symbol, full=True, db=db)
            except Exception:
                rolling_failed += 1
            reporter.update(index, current_symbol=symbol, failed=rolling_failed)

        reporter.start("periods", len(success_symbols), "补齐周 K 和月 K；因子沿用前序结果")
        period_done = set()

        def period_progress(event):
            if event.get("event") == "item_done":
                period_done.add(event.get("symbol"))
                reporter.update(len(period_done), current_symbol=event.get("symbol"))

        periods = service.update_pool_periods(
            success_symbols, start_date=date(2011, 1, 1), end_date=end_date,
            batch_size=50, sync_factors=False,
            progress_callback=period_progress,
        )
        reporter.finish(f"周/月完成：{periods.get('success')} 成功，{periods.get('failed')} 失败")

        reporter.start("indicators", len(success_symbols), "生成指标和趋势缓存")
        indicator_failed = 0
        completed = 0
        for chunk in _chunks(success_symbols, 100):
            result = rebuild_all(symbols=chunk, db=db, partial=True)
            completed += len(chunk)
            indicator_failed += int(result.get("failed", 0))
            reporter.update(completed, failed=indicator_failed, message="指标按 100 只分块写入")

        activation = activate_market_universe(
            db=db, selected_etfs=selected_etfs, backfilled_symbols=set(success_symbols),
        )
        summary = {
            "ok": not failed,
            "end_date": end_date.isoformat(),
            "requested_symbols": len(symbols),
            "backfill_succeeded": len(success_symbols),
            "backfill_failed": len(failed),
            "rolling_failed": rolling_failed,
            "periods": {"success": periods.get("success"), "failed": periods.get("failed")},
            "indicator_failed": indicator_failed,
            "activation": activation,
        }
        reporter.start("done", len(symbols), "一期扩容完成" if not failed else "一期扩容完成但有失败项")
        with db.connect() as conn:
            raw_rows = conn.execute("SELECT COUNT(*) FROM market_data_raw").fetchone()[0]
        reporter.update(len(symbols), success=len(success_symbols), failed=len(failed), rows=raw_rows)
        reporter.finish(json.dumps(summary, ensure_ascii=False))
        return summary
    except Exception as exc:
        progress.fail(exc)
        raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="仅用于首批压测；正式全量不传")
    args = parser.parse_args()
    result = run_all(args)
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
