"""员工唯一能用的接口：只依赖 results（spec §4）。

ctx 不暴露 store / queue / window 属性：窗口由 runner 借好后只留下 shop_id，
队列状态归 queue.py，员工没有任何直接写状态的入口。
"""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from .results import Transient, is_transient

# 只读调用遇临时故障的重试间隔：共 3 次，之后交 Transient 回队尾。
RETRY_DELAYS = (2, 5, 15)


class Ctx:
    item: Any                      # 当前明细；pull 时为 None（Item 由任务 04 提供）
    shop_id: str | None            # runner 已借好的窗口

    def __init__(
        self,
        *,
        item: Any = None,
        shop_id: str | None = None,
        tool: Callable[..., Awaitable[Any]] | None = None,
        log_writer: Callable[[str, dict], None] | None = None,
        checkpoint: Callable[[dict], None] | None = None,
        sleep: Callable[[float], Awaitable[Any]] | None = None,
        progress: dict | None = None,
    ) -> None:
        """生产构造只接收回调；进度从确认点带入以支持续跑。"""
        self.item = item
        self.shop_id = shop_id
        self.logs: list[tuple[str, dict]] | None = None   # 只有 for_test 收集
        self._tool = tool
        self._log_writer = log_writer
        self._checkpoint = checkpoint
        self._sleep = sleep or asyncio.sleep
        self._progress: dict = {} if progress is None else dict(progress)

    @classmethod
    def for_test(cls, *, sleep, tool=None, shop_id=None, progress=None) -> "Ctx":
        """仅测试用：无窗口、无库；sleep 可注入以跳过重试等待。"""
        ctx = cls(sleep=sleep, tool=tool, shop_id=shop_id, progress=progress)
        ctx.logs = []
        return ctx

    async def browser(self, action: str, **params) -> Any:
        """转成 tools/browser.*；窗口是 runner 借的，这里只带 shop_id。"""
        if self.shop_id is None:
            raise RuntimeError("没有已借窗口：browser 只能在 runner 借好 shop_id 后调用")
        if self._tool is None:
            raise RuntimeError("没有工具回调：browser 需要注入 tool")
        return await self._tool(f"browser.{action}", shop_id=self.shop_id, **params)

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
