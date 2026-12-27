from __future__ import annotations

import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from coeus import settings_store as ss
from coeus import updates
from coeus.config import Settings
from coeus.db import session_scope
from coeus.jobs import archive, keep

log = logging.getLogger(__name__)


def build_scheduler(settings: Settings) -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=settings.timezone)
    with session_scope() as db:
        at = str(ss.get(db, "archive.schedule_time") or "01:30")
    hh, mm = (int(x) for x in at.split(":"))

    def tick():
        # Also run between the daily times: it catches up on days missed while Coeus was off.
        archive.plan_due(settings)
        archive.run_worker(settings)

    sched.add_job(tick, CronTrigger(hour=hh, minute=mm, timezone=settings.timezone),
                  id="archive-daily", replace_existing=True, misfire_grace_time=6 * 3600,
                  coalesce=True)
    sched.add_job(tick, "interval", minutes=10, id="archive-worker", replace_existing=True,
                  max_instances=1, coalesce=True)
    sched.add_job(archive.check_backup, CronTrigger(hour=9, minute=0,
                                                    timezone=settings.timezone),
                  args=[settings], id="backup-check", replace_existing=True)
    sched.add_job(keep.clean_own_recordings, "interval", hours=1, args=[settings],
                  id="own-recordings", replace_existing=True)
    sched.add_job(keep.cycle, "interval", minutes=5, args=[settings], id="keep-cycle",
                  replace_existing=True, max_instances=1, coalesce=True)
    sched.add_job(updates.look, "interval", hours=24, id="updates", replace_existing=True,
                  next_run_time=datetime.now(sched.timezone) + timedelta(minutes=1))
    sched.add_job(archive.cleanup_events, CronTrigger(hour=4, minute=10,
                                                      timezone=settings.timezone), args=[settings],
                  id="events-cleanup", replace_existing=True)
    return sched


def reschedule_daily(sched: BackgroundScheduler, at: str) -> None:
    hh, mm = (int(x) for x in at.split(":"))
    sched.reschedule_job("archive-daily", trigger=CronTrigger(hour=hh, minute=mm,
                                                              timezone=sched.timezone))
