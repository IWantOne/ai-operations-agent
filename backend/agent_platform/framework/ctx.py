"""员工唯一能用的接口：只依赖 results（spec §4）。

ctx 不暴露 store / queue / window 池属性：窗口由 runner 借好后只留下 shop_id，
队列状态归 queue.py，员工没有任何直接写状态的入口。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, AsyncIterator, Awaitable, Callable

from .results import Transient, is_transient

# 只读调用遇临时故障的重试间隔：共 3 次，之后交 Transient 回队尾。
RETRY_DELAYS = (2, 5, 15)


class Ctx:
    item: Any                      # 当前明细；pull 时为 None（Item 由任务 04 提供）
    shop_id: str | None            # 当前窗口；块外为 None

    def __init__(
        self,
        *,
        item: Any = None,
        shop_id: str | None = None,
        tool: Callable[..., Awaitable[Any]] | None = None,
        script: Callable[..., Awaitable[Any]] | None = None,
        services: SimpleNamespace | None = None,
        log_writer: Callable[[str, dict], None] | None = None,
        checkpoint: Callable[[dict], None] | None = None,
        sleep: Callable[[float], Awaitable[Any]] | None = None,
        progress: dict | None = None,
        borrow: Callable[[], Awaitable[Any]] | None = None,
        give_back: Callable[[Any], Awaitable[None]] | None = None,
        debug_port: Callable[[str], Awaitable[int]] | None = None,
        already_borrowed: bool = False,
    ) -> None:
        """生产构造只接收回调；进度从确认点带入以支持续跑。"""
        self.item = item
        self.shop_id = shop_id
        self.logs: list[tuple[str, dict]] | None = None   # 只有 for_test 收集
        self._tool = tool
        self._script = script
        self._services = services
        self._log_writer = log_writer
        self._checkpoint = checkpoint
        self._sleep = sleep or asyncio.sleep
        self._progress: dict = {} if progress is None else dict(progress)
        self._borrow = borrow
        self._give_back = give_back
        self._debug_port = debug_port
        self._loaned = already_borrowed     # runner 已整段借好窗口
        self._window_open = False           # ctx.window() 块内不再嵌套借窗

    @classmethod
    def for_test(cls, *, sleep, tool=None, script=None, services=None, shop_id=None,
                 progress=None, borrow=None, give_back=None, debug_port=None,
                 already_borrowed=False) -> "Ctx":
        """仅测试用：无窗口、无库；sleep 可注入以跳过重试等待。"""
        ctx = cls(sleep=sleep, tool=tool, script=script, services=services, shop_id=shop_id,
                  progress=progress, borrow=borrow, give_back=give_back,
                  debug_port=debug_port, already_borrowed=already_borrowed)
        ctx.logs = []
        return ctx

    @property
    def services(self) -> SimpleNamespace:
        """只读业务入口：store 是业务库，connections 是外部连接配置。"""
        if self._services is None:
            raise RuntimeError("没有注入 services：需要 runner 构造 ctx 时提供")
        return self._services

    async def browser(self, action: str, **params) -> Any:
        """转成 tools/browser.*；窗口是 runner 借的，这里只带 shop_id。"""
        if self.shop_id is None:
            raise RuntimeError("没有已借窗口：browser 只能在借到窗口后调用")
        if self._tool is None:
            raise RuntimeError("没有工具回调：browser 需要注入 tool")
        return await self._tool(f"browser.{action}", shop_id=self.shop_id, **params)

    async def tool(self, name: str, *, readonly: bool, **params) -> Any:
        """调用 tools/ 注册的工具；browser.* 自动带上当前窗口的 shop_id。"""
        if type(readonly) is not bool:
            raise TypeError("readonly 必须是显式的布尔值")
        if self._tool is None:
            raise RuntimeError("没有工具回调：tool 需要注入 tool")
        if name.startswith("browser."):
            if self.shop_id is None:
                raise RuntimeError("没有已借窗口：browser.* 只能在借到窗口后调用")
            params["shop_id"] = self.shop_id

        async def invoke():
            return await self._tool(name, **params)

        return await self.call(invoke, readonly=readonly)

    async def script(self, argv: list[str], **options) -> Any:
        """通过 runtime 执行受管脚本；argv 只接受字符串列表。"""
        if self._script is None:
            raise RuntimeError("没有脚本回调：script 需要 runner 注入 runtime")
        if not isinstance(argv, list) or not all(isinstance(arg, str) for arg in argv):
            raise ValueError("script 的 argv 必须是非空字符串列表")
        return await self._script(argv, **options)

    async def call(self, fn, *args, readonly: bool, **kw) -> Any:
        """readonly=True：临时故障当场重试 3 次；False：不重试，原样抛出。"""
        retries = 0
        while True:
            try:
                return await fn(*args, **kw)
            except Exception as exc:
                if not readonly or not is_transient(exc):
                    raise
                if retries == len(RETRY_DELAYS):
                    raise Transient(f"{type(exc).__name__}: {exc}") from exc
                await self._sleep(RETRY_DELAYS[retries])
                retries += 1

    @asynccontextmanager
    async def window(self) -> AsyncIterator[str]:
        """按步骤借窗：块内 shop_id / browser / debug_port 可用，块结束立即归还。"""
        if self._window_open:
            raise RuntimeError("ctx.window() 不能嵌套：一次执行同时只借一个窗口")
        if self.shop_id is not None:
            if not self._loaned:
                raise RuntimeError("已有未归还的窗口，不能重复借窗")
            yield self.shop_id          # 整段借好的员工不再重复借
            return
        if self._borrow is None or self._give_back is None:
            raise RuntimeError("没有借窗回调：window() 需要 runner 注入 borrow/give_back")
        self._window_open = True
        lease = None
        try:
            lease = await self._borrow()        # 借不到抛 WindowNotReady，由 runner 结算
            self.shop_id = lease.shop_id
            yield lease.shop_id
        finally:
            self._window_open = False
            self.shop_id = None
            if lease is not None:
                await self._give_back(lease)

    async def debug_port(self) -> int:
        """当前窗口的页面调试端口（摄影脚本用）。"""
        if self.shop_id is None:
            raise RuntimeError("没有已借窗口：debug_port 只能在借到窗口后调用")
        if self._debug_port is None:
            raise RuntimeError("没有调试端口回调：debug_port 需要 runner 注入")
        return await self._debug_port(self.shop_id)

    def log(self, action: str, content: dict) -> None:
        """正式运行只走 log_writer；logs 列表是 for_test 的收集器。"""
        if self._log_writer is not None:
            self._log_writer(action, content)
        if self.logs is not None:
            self.logs.append((action, content))

    def save_progress(self, value: dict) -> None:
        """确认点：已成功的步骤落在这里，重跑从这里接上。
        本轮一旦 mark_submitted，_submitted 就不可撤销：传入值缺它或给 False 都强制为 True。"""
        progress = dict(value)
        if self.submitted:
            progress["_submitted"] = True
        self._progress = progress
        if self._checkpoint is not None:
            self._checkpoint(dict(progress))

    @property
    def progress(self) -> dict:
        return dict(self._progress)

    def mark_submitted(self) -> None:
        """提交前调用：标记并入确认点落盘，之后异常/超时由 runner 记 NeedsReview。"""
        self.save_progress({**self._progress, "_submitted": True})

    @property
    def submitted(self) -> bool:
        return self._progress.get("_submitted") is True
