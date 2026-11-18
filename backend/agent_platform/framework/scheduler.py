"""定时调用 pull（spec §5a）：启动不补跑，停机/停用期间错过多个时刻也只拉一次。"""
from __future__ import annotations

import time

from ..scheduler.cron import next_after, parse
from .results import Failed, NeedsReview, Succeeded

SCHEMA = """
CREATE TABLE IF NOT EXISTS pull_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_key TEXT NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    status TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS pull_run_employee ON pull_run(employee_key, id);
"""

# 触发结果落 pull_run：只认三种结果，别的类型让 KeyError 直接暴露。
STATUS = {Succeeded: "SUCCEEDED", Failed: "FAILED", NeedsReview: "NEEDS_REVIEW"}


class Scheduler:
    """每个员工一个"上次检查时间"：只看它之后的第一个时刻，错过的不逐个补。"""

    def __init__(self, store, runner, crons: dict[str, str], *, clock=time.time) -> None:
        self.store = store
        self.runner = runner
        self.crons = {key: parse(expression) for key, expression in crons.items()}
        self.clock = clock
        self.enabled = True
        now = clock()
        self._checked = {key: now for key in self.crons}     # 启动时为当前时间，不补跑

    async def tick(self) -> list[str]:
        now = self.clock()
        fired: list[str] = []
        for key, spec in self.crons.items():
            previous, self._checked[key] = self._checked[key], now
            if not self.enabled:
                continue                                     # 停用也推进，重新开启不补跑
            if next_after(spec, previous) > now:
                continue
            result = await self.runner.pull(key)
            self._record(key, now, result)
            fired.append(key)
        return fired

    def last(self, key: str) -> dict | None:
        return self.store.one(
            "SELECT * FROM pull_run WHERE employee_key=? ORDER BY id DESC LIMIT 1", (key,))

    def _record(self, key: str, started_at: float, result) -> None:
        self.store.insert("pull_run", {
            "employee_key": key, "started_at": started_at, "finished_at": self.clock(),
            "status": STATUS[type(result)], "reason": getattr(result, "reason", ""),
            "evidence": getattr(result, "evidence", "")})
