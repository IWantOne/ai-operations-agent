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

# 网络/超时等临时故障的当场重试间隔：只读调用、以及提交前写操作，共 3 次。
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
        holder: dict | None = None,
        deadline: float | None = None,
        relogin: Callable[[str, bool, set[str]], Awaitable[Any]] | None = None,
        block: Callable[[str, str], None] | None = None,
        step: Callable[[str], None] | None = None,
        step_keys: set[str] | None = None,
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
        self._holder = holder if holder is not None else {"lease": None}
        self._deadline = deadline
        self._relogin = relogin
        self._block = block
        self._step = step
        self._step_keys = set(step_keys or ())
        self.current_step = ""
        self.steps: list[str] = []

    @classmethod
    def for_test(cls, *, sleep, tool=None, script=None, services=None, shop_id=None,
                 progress=None, borrow=None, give_back=None, debug_port=None,
                 already_borrowed=False, holder=None, deadline=None, relogin=None, block=None,
                 step=None, step_keys=None) -> "Ctx":
        """仅测试用：无窗口、无库；sleep 可注入以跳过重试等待。"""
        ctx = cls(sleep=sleep, tool=tool, script=script, services=services, shop_id=shop_id,
                  progress=progress, borrow=borrow, give_back=give_back,
                  debug_port=debug_port, already_borrowed=already_borrowed,
                  holder=holder, deadline=deadline, relogin=relogin, block=block, step=step,
                  step_keys=step_keys)
        ctx.logs = []
        return ctx

    @property
    def deadline(self) -> float | None:
        """本次明细的 loop 时钟截止点；员工据此把长等待切成可回队尾的段。"""
        return self._deadline

    def remaining_seconds(self) -> float | None:
        if self._deadline is None:
            return None
        return max(0.0, self._deadline - asyncio.get_running_loop().time())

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
        """临时故障当场重试：只读 3 次；写操作已 mark_submitted 不重试。

        重试耗尽抛 Transient（已提交的写操作立即抛），由 runner 判 Failed/NeedsReview，
        不再回队尾。
        """
        retries = 0
        while True:
            try:
                return await fn(*args, **kw)
            except Exception as exc:
                if not is_transient(exc):
                    raise
                if not readonly and self.submitted:
                    raise Transient(f"网络失败：{type(exc).__name__}: {exc}") from exc
                if retries == len(RETRY_DELAYS):
                    raise Transient(
                        f"网络失败，已当场重试 {len(RETRY_DELAYS)} 次："
                        f"{type(exc).__name__}: {exc}") from exc
                await self._sleep(RETRY_DELAYS[retries])
                retries += 1

    @asynccontextmanager
    async def window(self, shop_id: str | None = None) -> AsyncIterator[str]:
        """按步骤借窗：块内 shop_id / browser / debug_port 可用，块结束立即归还。

        给了 shop_id 就借这个已知窗口（如提交时的窗口）；否则按 sid 解析紫鸟账号。
        """
        if self._window_open:
            raise RuntimeError("ctx.window() 不能嵌套：一次执行同时只借一个窗口")
        if shop_id is not None:
            shop_id = str(shop_id).strip()
            if not shop_id:
                raise ValueError("ctx.window(shop_id) 的 shop_id 不能为空")
        if self.shop_id is not None:
            if not self._loaned:
                raise RuntimeError("已有未归还的窗口，不能重复借窗")
            yield self.shop_id          # 整段借好的员工不再重复借
            return
        if self._borrow is None or self._give_back is None:
            raise RuntimeError("没有借窗回调：window() 需要 runner 注入 borrow/give_back")
        self._window_open = True
        try:
            # 借不到抛 WindowNotReady，由 runner 结算
            self._holder["lease"] = await self._borrow(shop_id)
            self.shop_id = self._holder["lease"].shop_id
            if not self._step_keys or "borrow" in self._step_keys:
                self.step("borrow")
            yield self.shop_id
        finally:
            self._window_open = False
            self.shop_id = None
            lease = self._holder["lease"]
            self._holder["lease"] = None
            if lease is not None:
                await self._give_back(lease)

    def step(self, key: str) -> None:
        """进入当前步骤：runner 写 detail_run.step/step_started_at/steps_done。"""
        key = str(key or "").strip()
        if not key:
            raise ValueError("step key 不能为空")
        if self._step_keys and key not in self._step_keys:
            raise ValueError(f"步骤 {key} 未在 manifest.steps 中声明")
        self.current_step = key
        self.steps.append(key)
        if self._step is not None:
            self._step(key)

    async def relogin(self, reason: str, *, next_candidate: bool,
                      tried: set[str]) -> str:
        """登录失败后由 window.py 关窗/重开；返回新窗口的 shop_id。"""
        if self._relogin is None or self._holder.get("lease") is None:
            raise RuntimeError("没有可重开的窗口")
        self._holder["lease"] = await self._relogin(reason, next_candidate, tried)
        self.shop_id = self._holder["lease"].shop_id
        return self.shop_id

    def block_account(self, reason: str) -> None:
        """把当前账号记为“卖家中心登录受阻”，后续候选跳过。"""
        if self._block is not None and self.shop_id is not None:
            self._block(self.shop_id, reason)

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
        本轮一旦 mark_submitted / mark_confirmed，对应标记就不可撤销：
        传入值缺它或给 False 都强制为 True。"""
        progress = dict(value)
        if self.submitted:
            progress["_submitted"] = True
        if self.confirmed:
            progress["_confirmed"] = True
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

    def mark_confirmed(self) -> None:
        """提交结果已确认（拿到会话 / Case 已落库）后调用；只能在 mark_submitted 之后。
        确认点落盘后，重启续跑不再按“已提交、结果未知”判需人工。"""
        if not self.submitted:
            raise RuntimeError("mark_confirmed 只能在 mark_submitted 之后调用")
        self.save_progress({**self._progress, "_confirmed": True})

    @property
    def confirmed(self) -> bool:
        return self._progress.get("_confirmed") is True
