"""Task definitions and handler registration, without dispatch or retry."""
import json
import math
from ..executions.context import Job
from ..scheduler import cron


class TaskDefinitions:
    def __init__(self, store, clock, timing_settings):
        self.store, self.clock, self.timing_settings = store, clock, timing_settings
        self.jobs = {}

    def register(self, name, run, *, restart_safe=False):
        if name in self.jobs:
            raise ValueError(f"Handler already registered: {name}")
        if type(restart_safe) is not bool:
            raise ValueError("restart_safe must be an explicit boolean")
        self.jobs[name] = Job(run, restart_safe)

    def create_task(self, name, *, employee_key="default", handler,
                    input_data=None, timeout_seconds=None, resume_enabled=False,
                    schedules=None):
        if timeout_seconds is None:
            timeout_seconds = self.timing_settings.read()["task_timeout_seconds"]
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        now = self.clock()
        data = {"schedules": schedules or [], "schedule_next": {}}
        for item in data["schedules"]:
            if not isinstance(item.get("key"), str) or not item["key"]:
                raise ValueError("定时计划需要名称")
            if item.get("cron"):
                next_at = cron.next_after(cron.parse(item["cron"]), now)
            else:
                step = item.get("interval_seconds")
                if type(step) not in (int, float) or not math.isfinite(step) or step <= 0:
                    raise ValueError("定时计划的间隔必须大于零，或改用 5 段 cron 表达式")
                next_at = now + step
            if not isinstance(item.get("first_at", next_at), (int, float)) or not math.isfinite(item.get("first_at", next_at)):
                raise ValueError("first_at must be a finite timestamp")
            if item["key"] in data["schedule_next"]:
                raise ValueError("schedule keys must be unique within a task")
            data["schedule_next"][item["key"]] = item.get("first_at", next_at)
        return self.store.insert("task_info", {
            "name": name, "employee_key": employee_key, "handler": handler,
            "input_data": json.dumps(input_data or {}), "enabled": 1,
            "timeout_seconds": timeout_seconds, "resume_enabled": int(resume_enabled),
            "created_at": now, "sync_data": json.dumps(data),
        })

