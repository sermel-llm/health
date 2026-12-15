"""Задачи по расписанию внутри процесса веб-приложения (APScheduler, фоновый поток).

Сейчас одна задача — ночная резервная копия базы в HEALTH_BACKUP_TIME (местное время).
"""

import logging
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from health.backup import run_backup_logged
from health.settings import get_settings

log = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None


def start() -> None:
    global _scheduler
    settings = get_settings()
    if not settings.scheduler_enabled or _scheduler is not None:
        return
    hour, minute = (int(x) for x in settings.backup_time.split(":"))
    zone = ZoneInfo(settings.timezone)
    _scheduler = BackgroundScheduler(timezone=zone)
    _scheduler.add_job(
        run_backup_logged,
        CronTrigger(hour=hour, minute=minute, timezone=zone),
        id="backup",
        misfire_grace_time=3600,
        coalesce=True,
    )
    _scheduler.start()
    log.info("расписание: резервная копия в %s", settings.backup_time)


def next_backup():
    job = _scheduler.get_job("backup") if _scheduler else None
    return job.next_run_time if job else None


def shutdown() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
