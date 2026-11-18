"""定时调用 pull（spec §5a）：启动不补跑，停机/停用期间错过多个时刻也只拉一次。"""
from __future__ import annotations

import json
import time

from ..scheduler.cron import next_after, parse
from .results import Failed, NeedsReview, Result, Succeeded

# 自动任务开关存在 platform_setting；测试与迁移共用这份定义。
SCHEMA = """
CREATE TABLE IF NOT EXISTS platform_setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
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
AUTO_KEY = "auto_enabled"


class Scheduler:
    """每个员工一个"上次检查时间"：只看它之后的第一个时刻，错过的不逐个补。"""

    def __init__(self, store, runner, crons: dict[str, str], *, clock=time.time) -> None:
        self.store = store
        self.runner = runner
        self.crons = {key: parse(expression) for key, expression in crons.items()}
        self.clock = clock
        self._enabled = self._saved_auto()
        now = clock()
        self._checked = {key: now for key in self.crons}     # 启动时为当前时间，不补跑

    @property
    def enabled(self) -> bool:
        """自动任务总开关：开关值落 platform_setting，重启后保持。"""
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        if type(value) is not bool:
            raise ValueError("自动任务开关必须是布尔值")
        self._enabled = value
        with self.store.transaction():
            self.store.execute("INSERT INTO platform_setting (key,value) VALUES (?,?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                               (AUTO_KEY, json.dumps(value)))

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

    async def run_now(self, key: str) -> Result:
        """手动拉取一次：与定时触发一样写一行 pull_run，页面只调这里。"""
        started = self.clock()
        result = await self.runner.pull(key)
        self._record(key, started, result)
        return result

    def last(self, key: str) -> dict | None:
        return self.store.one(
            "SELECT * FROM pull_run WHERE employee_key=? ORDER BY id DESC LIMIT 1", (key,))

    def _saved_auto(self) -> bool:
        row = self.store.one("SELECT value FROM platform_setting WHERE key=?", (AUTO_KEY,))
        return True if row is None else bool(json.loads(row["value"]))

    def _record(self, key: str, started_at: float, result: Result) -> None:
        self.store.insert("pull_run", {
            "employee_key": key, "started_at": started_at, "finished_at": self.clock(),
            "status": STATUS[type(result)], "reason": getattr(result, "reason", ""),
            "evidence": getattr(result, "evidence", "")})
