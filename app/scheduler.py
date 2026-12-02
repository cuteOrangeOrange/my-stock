"""APScheduler 封装：进程内 cron，收盘后 15:35（周一至周五）。"""

from __future__ import annotations

import logging
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import Settings
from app.services.jobs import scheduled_job

logger = logging.getLogger(__name__)


def build_scheduler(settings: Settings) -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone=ZoneInfo(settings.timezone))
    scheduler.add_job(
        scheduled_job,
        trigger=CronTrigger(
            day_of_week="mon-fri",
            hour=settings.sync_hour,
            minute=settings.sync_minute,
            timezone=ZoneInfo(settings.timezone),
        ),
        args=[settings],
        id="close_review",
        name="收盘复盘",
        # 服务重启错过触发点时不要补跑（补跑会在次日盘前发一份过期复盘）
        misfire_grace_time=600,
        coalesce=True,
        max_instances=1,
        replace_existing=True,
    )
    return scheduler


def describe_jobs(scheduler: BackgroundScheduler | None) -> list[dict[str, str]]:
    if scheduler is None:
        return []
    return [
        {
            "id": job.id,
            "name": job.name,
            "next_run": job.next_run_time.isoformat() if job.next_run_time else "",
        }
        for job in scheduler.get_jobs()
    ]
