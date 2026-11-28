"""主循环：领明细、借窗、跑员工、结算（spec §5 与任务 04 定稿）。
结算只认 spec 那张表；give_back 失败只记日志、不改已定的结果，
这是 runner 唯一允许"捕获后记日志、不抛出"的位置。
"""
from __future__ import annotations
import asyncio
from dataclasses import dataclass
from functools import partial
import json
from typing import Any, Awaitable, Callable
from .ctx import Ctx
from ..connectors.cdp import CDPPortUnavailable
from .deadline import DETAIL_DEADLINE, DETAIL_RESERVE, RATE_LIMIT_RETRY
from .queue import Claim, DetailQueue
from .results import (Failed, Item, NeedsReview, RateLimited, ResourceUnavailable, Result,
                      Succeeded, Transient, WindowNotReady)
PAUSE_PREFIX = "paused:"
class _BorrowFailed(WindowNotReady):
    """借窗阶段被拒（CLOSING、容量满、超时）：框架原因，不覆盖员工上一次原因，也不计入 8 次员工重试。"""
@dataclass(frozen=True)
class Employee:
    """员工：拉取只通知，处理一条明细一个批次。"""
    key: str
    pull: Callable[[Ctx], Awaitable[list[Item]]]
    run: Callable[[Item, Ctx], Awaitable[Result]]
    needs_window: bool = True
    detail_timeout: float | None = None
    steps: tuple[dict, ...] = ()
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
        self._paused: dict[str, dict] = {}
        self._load_paused()
    # ---------- 主循环 ----------
    async def tick(self) -> list[asyncio.Task]:
        claims = self.queue.claim(
            self.concurrency, self.windows.shop_of, employees=set(self.employees) - set(self._paused),
            window_blocked=self.windows.blocked,
            window_employees={key for key, emp in self.employees.items() if emp.needs_window})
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
        if progress.get("_submitted") is True and progress.get("_confirmed") is not True:
            self._settle(claim, NeedsReview("上次已提交，结果未确认，请人工核对"))
            return
        holder: dict[str, Any] = {"lease": None}
        ctx: Ctx | None = None
        limit: Any = None
        try:
            if employee.needs_window:
                holder["lease"] = await self._borrow(claim)
                self.queue.step(claim.run_id, "borrow")
            deadline = asyncio.get_running_loop().time() + timeout
            ctx = self._context(claim, holder, progress, deadline)
            timing = {}
            if self.services is not None and getattr(self.services, "timing", None) is not None:
                timing = self.services.timing.read()
            tokens = (
                DETAIL_DEADLINE.set(deadline),
                DETAIL_RESERVE.set(float(timing.get("detail_timeout_reserve_seconds", 120))),
                RATE_LIMIT_RETRY.set(float(timing.get("codex_rate_limit_retry_seconds", 300))),
            )
            try:
                async with asyncio.timeout_at(deadline) as limit:
                    result = await employee.run(ctx.item, ctx)
            finally:
                for var, token in zip(
                        (DETAIL_DEADLINE, DETAIL_RESERVE, RATE_LIMIT_RETRY), tokens):
                    var.reset(token)
            self._settle(claim, result)
        except asyncio.CancelledError:
            raise
        except ResourceUnavailable as exc:
            self._pause(claim.employee, exc)
            self._requeue(claim, ctx, "RESOURCE", exc)
        except WindowNotReady as exc:
            self._requeue(claim, ctx, "WINDOW", exc)
        except RateLimited as exc:
            self._requeue(claim, ctx, "RATE_LIMIT", exc)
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
            if holder["lease"] is not None:
                await self._give_back(claim, holder["lease"])
    def _context(self, claim: Claim, holder: dict, progress: dict,
                 deadline: float | None = None) -> Ctx:
        """整段借好的员工复用 runner 的租约；按步借窗的员工由 ctx.window() 自己借还。"""
        lease = holder["lease"]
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
            borrow=lambda shop_id=None: self._borrow(claim, shop_id),
            give_back=lambda borrowed: self._give_back(claim, borrowed),
            debug_port=self.debug_port, already_borrowed=lease is not None,
            holder=holder, deadline=deadline,
            relogin=lambda reason, next_candidate, tried: self._relogin(
                claim, holder, reason, next_candidate, tried),
            block=self.windows.mark_blocked,
            step=lambda key: self.queue.step(claim.run_id, key),
            step_keys={item["key"] for item in self.employees[claim.employee].steps})
    async def _relogin(self, claim: Claim, holder: dict, reason: str,
                       next_candidate: bool, tried: set[str]) -> Any:
        try:
            async with asyncio.timeout(self.borrow_timeout):
                holder["lease"] = await self.windows.relogin(
                    holder["lease"], claim.run_id, claim.sid, reason=reason,
                    next_candidate=next_candidate, tried=tried)
                return holder["lease"]
        except TimeoutError as exc:
            raise _BorrowFailed(f"重新开店超时 {self.borrow_timeout} 秒") from exc
        except WindowNotReady as exc:
            raise _BorrowFailed(str(exc)) from exc
        except CDPPortUnavailable as exc:
            raise _BorrowFailed(f"{type(exc).__name__}: {exc}") from exc
    async def _tool_call(self, run_id: int | None, name: str, **params: Any) -> Any:
        """tools/ 的页面工具收 shop；ctx 传出来的是 shop_id。"""
        if name.startswith("browser."):
            params["shop"] = params.pop("shop_id")
        return await self.tool(name, run_id, **params)
    async def _borrow(self, claim: Claim, shop_id: str | None = None) -> Any:
        try:
            async with asyncio.timeout(self.borrow_timeout):
                if shop_id:
                    return await self.windows.borrow_shop(claim.run_id, shop_id)
                return await self.windows.borrow(claim.run_id, claim.sid)
        except TimeoutError as exc:
            raise _BorrowFailed(f"借窗超时 {self.borrow_timeout} 秒") from exc
        except WindowNotReady as exc:
            raise _BorrowFailed(str(exc)) from exc
        except CDPPortUnavailable as exc:
            raise _BorrowFailed(f"{type(exc).__name__}: {exc}") from exc
    async def _give_back(self, claim: Claim, lease: Any) -> None:
        try:
            await self.windows.give_back(lease)
        except Exception as exc:
            self._log("WINDOW_GIVE_BACK_FAILED",
                      {**self._brief(claim), "lease_id": lease.id, "shop_id": lease.shop_id,
                       "error": f"{type(exc).__name__}: {exc}"})
    # ---------- 资源暂停 ----------
    def paused(self) -> dict[str, dict]:
        """当前暂停的员工：{员工: {resource, reason, since}}。"""
        return {key: dict(value) for key, value in self._paused.items()}
    def resume(self, employee_key: str) -> None:
        """恢复被资源暂停的员工；暂停状态从 platform_setting 一并删除。"""
        if employee_key not in self.employees:
            raise ValueError(f"未知员工：{employee_key}")
        self._paused.pop(employee_key, None)
        self.queue.store.execute("DELETE FROM platform_setting WHERE key=?",
                                 (PAUSE_PREFIX + employee_key,))
    def _load_paused(self) -> None:
        rows = self.queue.store.all(
            "SELECT key,value FROM platform_setting WHERE key LIKE 'paused:%'")
        for row in rows:
            key = row["key"][len(PAUSE_PREFIX):]
            if key in self.employees:
                self._paused[key] = json.loads(row["value"])

    def _pause(self, employee_key: str, exc: ResourceUnavailable) -> None:
        value = {"resource": exc.resource, "reason": exc.reason, "since": self.queue.clock()}
        self._paused[employee_key] = value
        self.queue.store.execute(
            "INSERT INTO platform_setting (key,value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (PAUSE_PREFIX + employee_key, json.dumps(value)))

    async def pull(self, key: str) -> Result:
        employee = self.employees[key]
        if key in self._pulling:
            return Failed("上一次拉取尚未结束，本次跳过")
        self._pulling.add(key)
        counts = {"total": 0, "new": 0, "requeued": 0, "unchanged": 0}
        try:
            ctx = Ctx(item=None, shop_id=None, services=self.services,
                      tool=None if self.tool is None else partial(self._tool_call, None),
                      log_writer=lambda action, content: self._log(action, {"employee": key, **content}))
            try:
                async with asyncio.timeout(self.pull_timeout) as limit:
                    items = await employee.pull(ctx)
                if not isinstance(items, list):
                    raise ValueError(f"pull 返回值不是 Item 列表：{type(items).__name__}")
                counts["total"] = len(items)
                for item in items:
                    if not isinstance(item, Item):
                        raise ValueError(f"pull 返回值不是 Item 列表：元素是 {type(item).__name__}")
                    outcome = self.queue.notify_result(key, item.business_key, sid=item.sid, payload=item.payload).outcome
                    counts[outcome] += 1
            except TimeoutError as exc:
                result: Result = (Failed(f"拉取超时 {self.pull_timeout} 秒") if limit.expired()
                                  else Failed(f"{type(exc).__name__}: {exc}"))
            except Exception as exc:
                result = Failed(f"{type(exc).__name__}: {exc}")
            else:
                result = Succeeded(f"拉到 {counts['total']} 条（新增 {counts['new']}，重新入队 "
                                   f"{counts['requeued']}，已在队列 {counts['unchanged']}）")
        finally:
            self._pulling.discard(key)
        self._log("PULL_FINISHED", {"employee": key, "status": _status_of(result),
                                    "reason": getattr(result, "reason", ""), "evidence": getattr(result, "evidence", ""), **counts})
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
        if kind != "RATE_LIMIT" and self._unconfirmed(ctx):
            self._settle(claim, NeedsReview(f"{type(exc).__name__}: {exc}"))
            return
        self.queue.requeue(claim.run_id, kind=kind, reason=str(exc),
                           worker=not isinstance(exc, _BorrowFailed),
                           delay=getattr(exc, "retry_after", None))
        self._log("DETAIL_REQUEUED", {**self._brief(claim), "kind": kind,
                                      "reason": str(exc)})

    def _fail(self, claim: Claim, ctx: Ctx | None, result: Failed) -> None:
        self._settle(claim, NeedsReview(result.reason) if self._unconfirmed(ctx) else result)

    @staticmethod
    def _unconfirmed(ctx: Ctx | None) -> bool:
        return ctx is not None and ctx.submitted and not ctx.confirmed

    def _log(self, action: str, content: dict) -> None:
        if self.log is not None:
            self.log(action, content)

    @staticmethod
    def _brief(claim: Claim) -> dict:
        return {"employee": claim.employee, "detail_id": claim.detail_id,
                "run_id": claim.run_id, "business_key": claim.business_key}
