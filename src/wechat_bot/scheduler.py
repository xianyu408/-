from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .executor import NetworkExecutor
from .models import ScheduleKind, TaskRecord, TaskSchedule
from .storage import Storage, utc_now

LOGGER = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")


class TaskScheduler:
    def __init__(self, storage: Storage, executor: NetworkExecutor, send_reply):
        self.storage = storage
        self.executor = executor
        self.send_reply = send_reply
        self.scheduler = BackgroundScheduler(timezone=SHANGHAI)

    def start(self) -> None:
        self.scheduler.start()
        self.reload_jobs()

    def shutdown(self) -> None:
        self.scheduler.shutdown(wait=False)

    def reload_jobs(self) -> None:
        self.scheduler.remove_all_jobs()
        for task in self.storage.list_active_tasks():
            self.add_or_update_job(task)
        LOGGER.info("Loaded %s active task(s)", len(self.storage.list_active_tasks()))

    def add_or_update_job(self, task: TaskRecord) -> None:
        trigger = self._build_trigger(task.schedule, task.next_run_at)
        if trigger is None:
            return
        self.scheduler.add_job(
            self.run_task,
            trigger=trigger,
            args=[task.id],
            id=f"task:{task.id}",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    def remove_job(self, task_id: int) -> None:
        job_id = f"task:{task_id}"
        if self.scheduler.get_job(job_id):
            self.scheduler.remove_job(job_id)

    def run_task(self, task_id: int) -> None:
        task = self.storage.get_task(task_id)
        if not task or task.status != "active":
            return
        started = utc_now()
        try:
            result = self.executor.execute(task.original_text, task.action)
            next_run = calculate_next_run(task.schedule, from_time=datetime.now(SHANGHAI))
            self.storage.update_task_run(task.id, next_run, result)
            self.storage.add_execution_log(
                task.id, task.owner, task.room_id, task.original_text, "success", result, None, started, utc_now()
            )
            self.send_reply(task.room_id, f"任务 {task.id} 执行完成：\n{result}")
            if task.schedule.kind == ScheduleKind.ONCE:
                self.storage.set_task_status(task.owner, task.id, "deleted")
            else:
                self.add_or_update_job(self.storage.get_task(task.id))
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("Task %s failed", task_id)
            error = str(exc)
            self.storage.add_execution_log(
                task.id, task.owner, task.room_id, task.original_text, "failed", None, error, started, utc_now()
            )
            self.send_reply(task.room_id, f"任务 {task.id} 执行失败：{error[:500]}")

    def _build_trigger(self, schedule: TaskSchedule, next_run_at: datetime | None):
        if schedule.kind == ScheduleKind.INTERVAL:
            return IntervalTrigger(seconds=schedule.interval_seconds or 3600, timezone=SHANGHAI)
        run_at = next_run_at or calculate_next_run(schedule, from_time=datetime.now(SHANGHAI))
        if run_at is None:
            return None
        return DateTrigger(run_date=run_at.astimezone(SHANGHAI), timezone=SHANGHAI)


def calculate_next_run(schedule: TaskSchedule, from_time: datetime | None = None) -> datetime | None:
    now = from_time or datetime.now(SHANGHAI)
    if now.tzinfo is None:
        now = now.replace(tzinfo=SHANGHAI)
    if schedule.kind == ScheduleKind.ONCE:
        return schedule.run_at
    if schedule.kind == ScheduleKind.INTERVAL:
        seconds = schedule.interval_seconds or 3600
        return now + timedelta(seconds=seconds)
    if schedule.kind in {ScheduleKind.DAILY, ScheduleKind.WEEKLY}:
        hour, minute = _parse_time_of_day(schedule.time_of_day or "09:00")
        weekdays = set(schedule.weekdays or range(1, 8))
        for day_offset in range(0, 15):
            candidate_date = (now + timedelta(days=day_offset)).date()
            candidate = datetime.combine(candidate_date, datetime.min.time(), tzinfo=SHANGHAI).replace(
                hour=hour, minute=minute
            )
            weekday = candidate.isoweekday()
            if weekday in weekdays and candidate > now:
                return candidate
    return None


def _parse_time_of_day(value: str) -> tuple[int, int]:
    hour, minute = value.split(":", 1)
    return int(hour), int(minute)
