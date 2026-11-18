"""Restricted task interface. Every external action becomes a child work request."""
import asyncio
import json
import time
from dataclasses import dataclass
from typing import Callable


class WindowLost(RuntimeError):
    pass


class WindowUnavailable(RuntimeError):
    """窗口或店铺身份未就绪：明细回队尾，不写结果。"""


@dataclass
class Job:
    run: Callable
    restart_safe: bool = False


class ExecutionContext:
    def __init__(self, controller, execution_id, attempt_id):
        self.__controller = controller
        self.id, self.attempt_id = execution_id, attempt_id
        self.input = json.loads(self.__row["run_input"])

    @property
    def __row(self):
        return self.__controller.execution(self.id)

    @property
    def data(self):
        return json.loads(self.__row["runtime_data"] or "{}")

    def save(self, **changes):
        data = self.data
        data.update(changes)
        self.__controller.store.update("execution_info", self.id, runtime_data=json.dumps(data))

    @property
    def skill(self):
        return self.__row["skill_content"]

    @property
    def progress(self):
        if self.__row["task_id"] is None:
            from ..workqueue import checkpoint_of
            return checkpoint_of(self.__controller, int(self.input["run_id"]))
        return json.loads(self.__row["resume_data"] or "{}")

    @property
    def resumable(self):
        return bool(self.__row["resume_enabled"])

    @property
    def task_id(self):
        value = self.__row["task_id"]
        return int(value) if value is not None else None

    def save_progress(self, value):
        if self.__row["task_id"] is None:
            from ..workqueue import checkpoint
            checkpoint(self.__controller, int(self.input["run_id"]), value)
            return
        if not self.__row["resume_enabled"]:
            raise ValueError("Checkpoint continuation is not enabled for this execution")
        self.__controller.store.update("execution_info", self.id, resume_data=json.dumps(value))

    def log(self, action, content):
        self.__controller._log(self.id, action, content)

    async def checkpoint(self):
        await self.__controller.checkpoint(self.id)

    async def sleep(self, seconds):
        remaining = max(0.0, seconds)
        while remaining > 0:
            await self.checkpoint()
            start = time.monotonic()
            await asyncio.sleep(min(remaining, self.__controller.poll_interval))
            remaining -= time.monotonic() - start

    async def window(self, shop_id):
        await self.checkpoint()
        s = self.__controller
        s._freeze(self.id)
        s.store.update("execution_info", self.id, wait_reason="WINDOW", waiting_since=s.clock())
        s._log(self.id, "window_wait", {"shop_id": shop_id})
        try:
            rid = s.submit_work("ziniao.acquire", {"shop_id": shop_id}, parent_attempt_id=self.attempt_id, execution_id=self.id)
            try:
                lease = await s.wait(rid, checkpoint=self.checkpoint)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise WindowUnavailable(f"{type(exc).__name__}: {exc}") from exc
            self.save(lease_id=lease["id"])
            return lease
        finally:
            # A handled acquisition error must not leave all later business time excluded.
            s.store.update("execution_info", self.id, wait_reason=None, waiting_since=None)
            if self.__row["status"] == "RUNNING" and self.__row["request_id"] not in s.stopping:
                s._resume_timer(self.id)

    def _shop(self, sid):
        try:
            return self.__controller.pool.shop_for(sid)
        except Exception as exc:
            raise WindowUnavailable(
                f"sid={sid} 解析店铺失败：{type(exc).__name__}: {exc}") from exc

    async def window_for(self, sid):
        """业务只提交店铺 sid；解析成紫鸟账号由资源层负责。"""
        return await self.window(self._shop(sid))

    async def step_window(self, sid):
        """step 级窗口会话：同店铺连续 step 复用同一个租约。"""
        shop = self._shop(sid)
        session = getattr(self, "_step_session", None)
        if session and session["shop_id"] == shop:
            return session["lease"]
        if session:
            try:
                await self.release(session["lease"]["id"])
            except Exception:
                pass
        lease = await self.window(shop)
        self._step_session = {"shop_id": shop, "lease": lease}
        return lease

    async def running_windows(self, sid):
        """该店铺 sid 对应的紫鸟账号当前已在运行的窗口（不是工作台开的）。"""
        return await self.__controller.pool.running_windows(self._shop(sid))

    async def debug_port(self, shop_id):
        """已借窗口的 CDP 调试端口；页面脚本只拿端口，不拿账号密码。"""
        browser = self.__controller.pool.browser
        if browser is None:
            raise RuntimeError("请先在「配置 → 工具 → 紫鸟连接」保存 WebDriver 连接")
        port = await browser.debug_port(str(shop_id))
        if not port:
            raise RuntimeError(f"店铺 {shop_id} 的窗口没有调试端口，请先确认窗口已打开")
        return int(port)

    async def release(self, lease_id):
        return await self.__controller.child(self.attempt_id, self.id, "ziniao.release", {"lease_id": lease_id}, control=True)

    def submit_work(self, kind, inputs):
        return self.__controller.submit_work(kind, inputs, parent_attempt_id=self.attempt_id,
                                             execution_id=self.id)

    async def wait(self, request_id):
        return await self.__controller.wait(request_id, checkpoint=self.checkpoint)

    async def run_step(self, handler, values=None):
        """在同一执行里按顺序跑员工步骤；不新建任务、不新建执行。"""
        job = self.__controller.jobs.get(handler)
        if job is None:
            raise ValueError(f"步骤未注册：{handler}")
        original = self.input
        self.input = {**original, **(values or {})}
        try:
            return await job.run(self)
        finally:
            self.input = original

    async def tool(self, name, **params):
        await self.checkpoint()
        return await self.__controller.child(self.attempt_id, self.id, "tool.call", {"name": name, "params": params})

    async def script(self, argv, **options):
        await self.checkpoint()
        if options.get("cwd") is not None:
            options["cwd"] = str(options["cwd"])
        return await self.__controller.child(self.attempt_id, self.id, "script.run", {"argv": argv, "options": options})

    async def human(self, reason):
        self.__controller.request_pause(self.id, reason)
        await self.checkpoint()
