"""组装：业务库 → 明细队列 → 窗口池 → 主循环 → 定时器（任务 05）。

员工从 employees/<key>/manifest.json 加载；导入失败只写一条 EMPLOYEE_LOAD_FAILED
并跳过该员工，其余员工和服务照常启动（任务 06–09 迁移期间靠这条规则活着）。
"""
from __future__ import annotations

import asyncio
import json
import time
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

from .connectors.connections import Connections
from .connectors.discovery import detect_webdriver
from .framework.queue import DetailQueue
from .framework.runner import Employee, Runner
from .framework.scheduler import Scheduler
from .framework.window import OPEN_LEASES, WindowPool
from .logs.writer import LogWriter
from .resources import directory
from .runtime import ScriptRuntime
from .scheduler.cron import parse
from .settings.integrations import IntegrationSettings
from .settings.timing import TimingSettings
from .settings.tools import ToolSettings
from .tools import (ToolRegistry, register_browser, register_codex, register_erp,
                    register_integrations)

EMPLOYEES = Path(__file__).resolve().parent / "employees"
WINDOW_EVENTS = {"FOREIGN_CLOSED", "WINDOW_GIVE_BACK_FAILED"}


class Application:
    """一次进程内的全部框架对象；主循环和页面都只碰这一个入口。"""

    def __init__(self, store, connections: Connections, *, employee_root: Path = EMPLOYEES,
                 clock=time.time, sleep=asyncio.sleep) -> None:
        self.store = store
        self.connections = connections
        self.clock = clock
        self.settings = TimingSettings(store)
        self.timing_settings = self.settings         # tools/ 与员工按这个入口读时限
        self.tool_settings = ToolSettings(store)
        self.integration_settings = IntegrationSettings(store)
        self.logs = {"system": LogWriter(store, "system_log"),
                     "execution": LogWriter(store, "execution_log"),
                     "window": LogWriter(store, "resource_log")}
        self.tools = ToolRegistry(store)
        register_codex(self)
        register_erp(self)
        register_integrations(self)
        register_browser(self)
        self.queue = DetailQueue(store, clock=clock)
        policy = self.settings.read_framework()
        self.windows = WindowPool(store, connections.browser, capacity=policy["concurrency"],
                                  resolve=lambda sid: directory.account_for(store, sid),
                                  lease_seconds=policy["window_lease_seconds"], clock=clock,
                                  log=self._log)
        self.pool = self.windows                     # tools/ 与连接配置按 pool.browser 取连接
        self.employees, self.manifests = self._load_employees(Path(employee_root))
        self.runtime = ScriptRuntime(store)
        self.services = SimpleNamespace(store=store, connections=connections,
                                        timing=self.settings,
                                        integrations=self.integration_settings)
        self.runner = Runner(
            self.queue, self.windows, self.employees, concurrency=policy["concurrency"],
            detail_timeout=policy["detail_timeout_seconds"],
            borrow_timeout=policy["borrow_timeout_seconds"],
            lease_seconds=policy["window_lease_seconds"],
            pull_timeout=policy["pull_timeout_seconds"], tool=self.tools.call,
            script=self.runtime.run, services=self.services,
            debug_port=self._debug_port, log=self._log, sleep=sleep)
        self.scheduler = Scheduler(
            store, self.runner, {key: meta["cron"] for key, meta in self.manifests.items()},
            clock=clock)

    # ---------- 主循环 ----------

    async def tick(self) -> None:
        await self.runner.tick()
        await self.scheduler.tick()
        await self.reclaim()

    async def reclaim(self) -> None:
        """回收失败不终止主循环：租约留在 CLOSING，下一拍重试，原因落日志和租约。"""
        try:
            await self.windows.reclaim()
        except Exception as exc:
            self.logs["window"].write(
                "RECLAIM_FAILED", {"error": f"{type(exc).__name__}: {exc}", "at": self.clock()},
                level="ERROR")

    async def drain(self) -> None:
        await self.runner.drain()

    def recover(self) -> int:
        return self.queue.recover()

    # ---------- 页面 ----------

    def snapshot(self) -> dict:
        leases = self.store.all(
            "SELECT id, run_id, shop_id, status, window_ref, requested_at, acquired_at, "
            "expires_at, released_at, error_message FROM resource_lease WHERE status IN "
            f"({','.join('?' for _ in OPEN_LEASES)}) ORDER BY id", OPEN_LEASES)
        return {
            "employees": [{"key": key, "name": meta["name"], "cron": meta["cron"],
                           "needs_window": meta["needs_window"]}
                          for key, meta in self.manifests.items()],
            "queue": self.queue.snapshot(),
            "windows": leases,
            "pulls": {key: self.scheduler.last(key) for key in self.manifests},
            "auto": self.scheduler.enabled,
        }

    async def inspect_window(self, lease_id: int) -> dict:
        row = self.store.one("SELECT * FROM resource_lease WHERE id=?", (int(lease_id),))
        if row is None:
            raise ValueError(f"租约不存在：{lease_id}")
        browser = self.connections.browser
        if browser is None:
            raise ValueError("当前没有配置紫鸟连接")
        ref = row["window_ref"] or row["shop_id"]
        return {"lease": {key: row[key] for key in
                          ("id", "run_id", "shop_id", "status", "window_ref")},
                "window_ref": ref, "observed": await browser.inspect(ref),
                "windows": await browser.find_windows(row["shop_id"]),
                "checked_at": self.clock()}

    # ---------- 连接动作：原队列动作改为直接调用 ----------

    async def detect_webdriver(self) -> dict:
        return await detect_webdriver(self.store, self.settings.read())

    async def verify_connection(self, values: dict) -> dict:
        return await self.connections.configure(self, values, save=False)

    async def save_connection(self, values: dict) -> dict:
        return await self.connections.configure(self, values, save=True)

    async def account_overview(self) -> dict:
        return await self.connections.account_overview()

    # ---------- 内部 ----------

    def _load_employees(self, root: Path) -> tuple[dict[str, Employee], dict[str, dict]]:
        employees: dict[str, Employee] = {}
        manifests: dict[str, dict] = {}
        for path in sorted(root.glob("*/manifest.json")):
            key = path.parent.name
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
                missing = [field for field in ("key", "name", "cron", "needs_window")
                           if field not in entry]
                if missing:
                    raise ValueError(f"manifest 缺少字段 {', '.join(missing)}")
                if entry["key"] != key:
                    raise ValueError(f"manifest key={entry['key']!r} 与目录名 {key!r} 不一致")
                if type(entry["needs_window"]) is not bool:
                    raise ValueError("needs_window 必须是显式布尔值")
                detail_timeout = entry.get("detail_timeout_seconds")
                if detail_timeout is not None and (type(detail_timeout) is not int
                                                   or detail_timeout <= 0):
                    raise ValueError("detail_timeout_seconds 必须是正整数")
                parse(entry["cron"])
                pull = import_module(f"{__package__}.employees.{key}.pull").pull
                run = import_module(f"{__package__}.employees.{key}.run").run
            except Exception as exc:
                self.logs["system"].write(
                    "EMPLOYEE_LOAD_FAILED",
                    {"employee": key, "reason": f"{type(exc).__name__}: {exc}",
                     "at": self.clock()}, level="ERROR")
                continue
            employees[key] = Employee(key=key, pull=pull, run=run,
                                      needs_window=entry["needs_window"],
                                      detail_timeout=detail_timeout)
            manifests[key] = {"name": entry["name"], "cron": entry["cron"],
                              "needs_window": entry["needs_window"]}
        return employees, manifests

    async def _debug_port(self, shop_id: str) -> int:
        browser = self.connections.browser
        if browser is None:
            raise ValueError("当前没有配置紫鸟连接，无法读取调试端口")
        return await browser.debug_port(str(shop_id))

    def _log(self, action: str, content: dict) -> None:
        """窗口事件进 resource_log，明细/拉取/员工日志进 execution_log。"""
        self.logs["window" if action in WINDOW_EVENTS else "execution"].write(action, content)
