from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_MISSED
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from audit.app_logger import get_logger
from core.settings import Settings

logger = get_logger(__name__)

# 标的大盘盘中快照的 cron 触发计划（本地时间）：交易时段内每 5 分钟一轮
# —— 9:35~11:30、13:00~15:00，含 15:00 收盘快照；午间休盘报价不更新，不安排。
# 单轮重算约 20 秒，远小于 5 分钟间隔。元素为 (hour, minute) cron 表达式。
INTRADAY_SNAPSHOT_CRONS: tuple[tuple[str, str], ...] = (
    ("9", "35-59/5"),
    ("10", "*/5"),
    ("11", "0-30/5"),
    ("13-14", "*/5"),
    ("15", "0"),
)
LIVE_LIST_CRON_HOUR = 14
LIVE_LIST_CRON_MINUTE = 30


@dataclass(slots=True)
class SchedulerManager:
    settings: Settings
    scheduler: BackgroundScheduler | None = None

    def start(
        self,
        update_job: Callable[[], None],
        intraday_snapshot_job: Callable[[], None] | None = None,
        industry_sync_job: Callable[[], None] | None = None,
        backup_job: Callable[[], None] | None = None,
        intraday_period_job: Callable[[], None] | None = None,
        live_list_job: Callable[[], None] | None = None,
    ) -> None:
        if self.scheduler is not None:
            return

        scheduler = BackgroundScheduler(timezone=self.settings.app.timezone)

        upd_h, upd_m = self.settings.app.update_time_after_close.split(":")
        scheduler.add_job(
            update_job,
            trigger=CronTrigger(day_of_week="mon-fri", hour=int(upd_h), minute=int(upd_m)),
            id="daily_update",
            replace_existing=True,
            # 允许 2 小时内的 misfire 补跑（执行器繁忙/进程短暂卡顿）；
            # 进程完全离线造成的错过由 app.main 的启动补偿兜底。
            misfire_grace_time=7200,
            coalesce=True,
        )

        if backup_job is not None:
            # 每日 DB 备份（P1-2）：凌晨 3:00 低峰执行，keep=1 只留最新一份；
            # 错过当天不补（次日再备），misfire 宽限 2h。
            scheduler.add_job(
                backup_job,
                trigger=CronTrigger(hour=3, minute=0),
                id="daily_db_backup",
                replace_existing=True,
                misfire_grace_time=7200,
                coalesce=True,
            )

        if industry_sync_job is not None:
            # 申万行业分类月度同步（TickFlow universes，免费）：每月 1 日凌晨
            # 低峰执行。申万官方每年 6/12 月调整成分、新股陆续纳入，月度足够；
            # 错过一两天无伤大雅，misfire 宽限 24h。
            scheduler.add_job(
                industry_sync_job,
                trigger=CronTrigger(day=1, hour=4, minute=30),
                id="stock_industry_sync",
                replace_existing=True,
                misfire_grace_time=86400,
                coalesce=True,
            )

        if intraday_snapshot_job is not None:
            # 标的大盘盘中快照：周一~周五交易时段每 5 分钟触发。任务内部
            # 再以 is_trading_day 兜底跳过节假日；单例运行器保证上一轮
            # 未结束时重复触发直接复用，不并发。间隔短，misfire 宽限 60s
            # 即可 —— 错过的一轮很快由下一轮接替。
            for idx, (hour, minute) in enumerate(INTRADAY_SNAPSHOT_CRONS):
                scheduler.add_job(
                    intraday_snapshot_job,
                    trigger=CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute),
                    id=f"intraday_snapshot_{idx}",
                    replace_existing=True,
                    misfire_grace_time=60,
                    coalesce=True,
                )

        if intraday_period_job is not None:
            # 周/月K 当期 bar 的盘中刷新：与看板快照同一批 5 分钟档位（日K不在
            # 此列，它只在 16:30 由日更写入）。任务内部以 is_realtime_available
            # 兜底（节假日/盘外直接跳过），单例运行器防重入。
            for idx, (hour, minute) in enumerate(INTRADAY_SNAPSHOT_CRONS):
                scheduler.add_job(
                    intraday_period_job,
                    trigger=CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute),
                    id=f"intraday_period_{idx}",
                    replace_existing=True,
                    misfire_grace_time=60,
                    coalesce=True,
                )

        if live_list_job is not None:
            # 实盘运行器：交易日 14:30 产出不可变盘中 revision。
            # 任务内部以 is_trading_day 兜底跳过节假日。
            scheduler.add_job(
                live_list_job,
                trigger=CronTrigger(
                    day_of_week="mon-fri", hour=LIVE_LIST_CRON_HOUR,
                    minute=LIVE_LIST_CRON_MINUTE,
                ),
                id="live_daily_list",
                replace_existing=True,
                misfire_grace_time=1800,
                coalesce=True,
            )

        # 任务执行异常/misfire 显式记日志（默认只进 apscheduler logger 的
        # 低级别记录，容易被淹没，P2-22）
        def _job_event(event):
            if event.exception:
                logger.error(
                    "Scheduled job %s raised: %s", event.job_id, event.exception, exc_info=event.exception
                )
            else:
                logger.warning("Scheduled job %s missed its run time", event.job_id)

        scheduler.add_listener(_job_event, EVENT_JOB_ERROR | EVENT_JOB_MISSED)

        scheduler.start()
        self.scheduler = scheduler
        logger.info("Scheduler started with %s jobs", len(scheduler.get_jobs()))

    def shutdown(self) -> None:
        if self.scheduler is None:
            return
        self.scheduler.shutdown(wait=False)
        logger.info("Scheduler stopped at %s", datetime.now().isoformat())
        self.scheduler = None

    def jobs_snapshot(self) -> list[dict[str, str]]:
        if self.scheduler is None:
            return []
        out: list[dict[str, str]] = []
        for job in self.scheduler.get_jobs():
            out.append({"id": job.id, "next_run": str(job.next_run_time)})
        return out
