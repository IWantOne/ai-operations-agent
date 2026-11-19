"""主循环：领明细、借窗、跑员工、结算（spec §5 与任务 04 定稿）。

结算只认 spec 那张表；give_back 失败只记日志、不改已定的结果，
这是 runner 唯一允许"捕获后记日志、不抛出"的位置。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import partial
from typing import Any, Awaitable, Callable

from .ctx import Ctx
from .queue import Claim, DetailQueue
from .results import (Failed, Item, NeedsReview, Result, Succeeded, Transient,
                      WindowNotReady)


@dataclass(frozen=True)
class Employee:
    """员工：拉取只通知，处理一条明细一个批次。"""
    key: str
    pull: Callable[[Ctx], Awaitable[list[Item]]]
    run: Callable[[Item, Ctx], Awaitable[Result]]
    needs_window: bool = True
    detail_timeout: float | None = None


def _status_of(result: Result) -> str:
    return {Succeeded: "SUCCEEDED", Failed: "FAILED", NeedsReview: "NEEDS_REVIEW"}[type(result)]


class Runner:
    """主循环。queue 只需 claim/finish/requeue/checkpoint/notify；windows 只需 shop_of/borrow/give_back。"""

    def __init__(self, queue: DetailQueue, windows: Any,
                 employees: dict[str, Employee], *, concurrency: int,
                 detail_timeout: float, borrow_timeout: float, lease_seconds: float,
                 pull_timeout: float, tool: Callable[..., Awaitable[Any]] | None = None,
                 script: Callable[..., Awaitable[Any]] | None = None, services: Any = None,
                 debug_port: Callable[[str], Awaitable[int]] | None = None,
                 log: Callable[[str, dict], None] | None = None,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        for key, timeout in [("(全局默认)", detail_timeout)] + [
                (emp.key, emp.detail_timeout or detail_timeout) for emp in employees.values()]:
            if timeout + borrow_timeout >= lease_seconds:
                raise ValueError(f"员工 {key} 的明细超时 {timeout} + 借窗超时 {borrow_timeout} "
                                 f">= 租约 {lease_seconds}，窗口可能先被回收")
        self.queue = queue
        self.windows = windows
        self.employees = employees
        self.concurrency = concurrency
        self.detail_timeout = detail_timeout
        self.borrow_timeout = borrow_timeout
        self.lease_seconds = lease_seconds
        self.pull_timeout = pull_timeout
        self.tool = tool
        self.script = script
        self.services = services
        self.debug_port = debug_port
        self.log = log
        self.sleep = sleep
        self._tasks: set[asyncio.Task] = set()
        self._pulling: set[str] = set()

    # ---------- 主循环 ----------

    async def tick(self) -> list[asyncio.Task]:
        claims = self.queue.claim(self.concurrency, self.windows.shop_of,
                                  employees=set(self.employees))
        tasks = []
        for claim in claims:
            task = asyncio.create_task(self._run_one(claim))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            tasks.append(task)
        return tasks

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*tuple(self._tasks))

    async def _run_one(self, claim: Claim) -> None:
        employee = self.employees[claim.employee]
        timeout = employee.detail_timeout or self.detail_timeout
        progress = self.queue.checkpoint_of(claim.detail_id)
        if progress.get("_submitted") is True:
            self._settle(claim, NeedsReview("上次已提交，结果未确认，请人工核对"))
            return
        ctx: Ctx | None = None
        lease: Any = None
        limit: Any = None
        try:
            if employee.needs_window:
                lease = await self._borrow(claim)
            ctx = self._context(claim, lease, progress)
            async with asyncio.timeout(timeout) as limit:
                result = await employee.run(ctx.item, ctx)
            self._settle(claim, result)
        except asyncio.CancelledError:
            raise
        except WindowNotReady as exc:
            self._requeue(claim, ctx, "WINDOW", exc)
        except Transient as exc:
            self._requeue(claim, ctx, "TRANSIENT", exc)
        except TimeoutError as exc:
            if limit is not None and limit.expired():
                self._fail(claim, ctx, Failed(f"明细超时 {timeout} 秒"))
            else:
                self._fail(claim, ctx, Failed(f"{type(exc).__name__}: {exc}"))
        except Exception as exc:
            self._fail(claim, ctx, Failed(f"{type(exc).__name__}: {exc}"))
        finally:
            if lease is not None:
                await self._give_back(claim, lease)

    def _context(self, claim: Claim, lease: Any, progress: dict) -> Ctx:
        """整段借好的员工复用 runner 的租约；按步借窗的员工由 ctx.window() 自己借还。"""
        return Ctx(
            item=Item(claim.business_key, claim.sid, claim.payload),
            shop_id=lease.shop_id if lease is not None else None,
            tool=None if self.tool is None else partial(self._tool_call, claim.run_id),
            script=None if self.script is None else partial(self.script, claim.run_id),
            services=self.services,
            log_writer=lambda action, content: self._log(
                action, {**content, **self._brief(claim)}),
            checkpoint=lambda value: self.queue.checkpoint(claim.run_id, value),
            sleep=self.sleep, progress=progress,
            borrow=lambda: self._borrow(claim),
            give_back=lambda borrowed: self._give_back(claim, borrowed),
            debug_port=self.debug_port, already_borrowed=lease is not None)

    async def _tool_call(self, run_id: int | None, name: str, **params: Any) -> Any:
        """tools/ 的页面工具收 shop；ctx 传出来的是 shop_id。"""
        if name.startswith("browser."):
            params["shop"] = params.pop("shop_id")
        return await self.tool(name, run_id, **params)

    async def _borrow(self, claim: Claim) -> Any:
        try:
            async with asyncio.timeout(self.borrow_timeout):
                return await self.windows.borrow(claim.run_id, claim.sid)
        except TimeoutError as exc:
            raise WindowNotReady(f"借窗超时 {self.borrow_timeout} 秒") from exc

    async def _give_back(self, claim: Claim, lease: Any) -> None:
        try:
            await self.windows.give_back(lease)
        except Exception as exc:
            self._log("WINDOW_GIVE_BACK_FAILED",
                      {**self._brief(claim), "lease_id": lease.id, "shop_id": lease.shop_id,
                       "error": f"{type(exc).__name__}: {exc}"})

    async def pull(self, key: str) -> Result:
        employee = self.employees[key]
        if key in self._pulling:
            return Failed("上一次拉取尚未结束，本次跳过")
        self._pulling.add(key)
        try:
            ctx = Ctx(item=None, shop_id=None,
                      tool=None if self.tool is None else partial(self._tool_call, None),
                      services=self.services,
                      log_writer=lambda action, content: self._log(
                          action, {"employee": key, **content}))
            try:
                async with asyncio.timeout(self.pull_timeout) as limit:
                    items = await employee.pull(ctx)
                if not isinstance(items, list):
                    raise ValueError(f"pull 返回值不是 Item 列表：{type(items).__name__}")
                for item in items:
                    if not isinstance(item, Item):
                        raise ValueError(f"pull 返回值不是 Item 列表：元素是 {type(item).__name__}")
                    self.queue.notify(key, item.business_key, sid=item.sid, payload=item.payload)
            except TimeoutError as exc:
                result: Result = (Failed(f"拉取超时 {self.pull_timeout} 秒")
                                  if limit.expired()
                                  else Failed(f"{type(exc).__name__}: {exc}"))
            except Exception as exc:
                result = Failed(f"{type(exc).__name__}: {exc}")
            else:
                result = Succeeded(f"{len(items)} 条")
        finally:
            self._pulling.discard(key)
        self._log("PULL_FINISHED", {"employee": key, "status": _status_of(result),
                                    "reason": getattr(result, "reason", ""),
                                    "evidence": getattr(result, "evidence", "")})
        return result

    def _settle(self, claim: Claim, result: Any) -> None:
        if not isinstance(result, (Succeeded, Failed, NeedsReview)):
            result = Failed(f"run 返回值不是三种结果：{type(result).__name__}")
        self.queue.finish(claim.run_id, result)
        self._log("DETAIL_FINISHED", {**self._brief(claim), "status": _status_of(result),
                                      "reason": getattr(result, "reason", ""),
                                      "evidence": getattr(result, "evidence", "")})

    def _requeue(self, claim: Claim, ctx: Ctx | None, kind: str,
                 exc: BaseException) -> None:
        if self._submitted(ctx):
            self._settle(claim, NeedsReview(f"{type(exc).__name__}: {exc}"))
            return
        self.queue.requeue(claim.run_id, kind=kind, reason=str(exc))
        self._log("DETAIL_REQUEUED", {**self._brief(claim), "kind": kind,
                                      "reason": str(exc)})

    def _fail(self, claim: Claim, ctx: Ctx | None, result: Failed) -> None:
        self._settle(claim, NeedsReview(result.reason) if self._submitted(ctx) else result)

    @staticmethod
    def _submitted(ctx: Ctx | None) -> bool:
        return ctx is not None and ctx.submitted

    def _log(self, action: str, content: dict) -> None:
        if self.log is not None:
            self.log(action, content)

    @staticmethod
    def _brief(claim: Claim) -> dict:
        return {"employee": claim.employee, "detail_id": claim.detail_id,
                "run_id": claim.run_id, "business_key": claim.business_key}
