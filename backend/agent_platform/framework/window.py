"""紫鸟窗口池：一次判定，借不到立刻报错（spec §3）。
租约状态沿用 resources/pool.py：OPENING → ACTIVE → CLOSING → RETURNED / FAILED。
不等待、不重试；残留窗口借窗时关掉并记 FOREIGN_CLOSED，关窗失败留 CLOSING 交 reclaim。
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Callable

from .results import WindowNotReady

OPENING = "OPENING"
ACTIVE = "ACTIVE"
CLOSING = "CLOSING"
RETURNED = "RETURNED"
FAILED = "FAILED"

# resource_info 用 CLOSED 表示没有窗口占着；OPEN 表示窗口已借出。
OPEN = "OPEN"
CLOSED = "CLOSED"

# 仍占着窗口/容量的租约；其余（RETURNED / FAILED）已结案。
OPEN_LEASES = (OPENING, ACTIVE, CLOSING)

SCHEMA = """
CREATE TABLE IF NOT EXISTS resource_info (
    id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'CLOSED', window_ref TEXT,
    last_checked_at REAL, error_message TEXT
);
CREATE TABLE IF NOT EXISTS resource_lease (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL,
    shop_id TEXT NOT NULL, resource_id INTEGER NOT NULL REFERENCES resource_info(id),
    status TEXT NOT NULL DEFAULT 'OPENING', window_ref TEXT,
    requested_at REAL NOT NULL DEFAULT 0, acquired_at REAL,
    expires_at REAL, released_at REAL, error_message TEXT
);
"""


@dataclass(frozen=True)
class Lease:
    """一次借到手的窗口。"""
    id: int
    run_id: int
    shop_id: str
    window_ref: str
    expires_at: float


class WindowPool:
    """store 需 execute/one/all/insert/update/transaction；browser 需 open/close/inspect/find_windows。"""

    def __init__(self, store: Any, browser: Any, *, capacity: int, resolve: Callable[[str], str],
                 lease_seconds: int, clock: Callable[[], float] = time.time,
                 log: Callable[[str, dict], None] | None = None) -> None:
        self.store = store
        self.browser = browser
        self.capacity = int(capacity)
        self.resolve = resolve
        self.lease_seconds = lease_seconds
        self.clock = clock
        self.log = log

    def shop_of(self, sid: str) -> str:
        """sid → 紫鸟账号；解析不了就是借不到窗口，不带猜测。"""
        try:
            shop_id = self.resolve(sid)
        except Exception as exc:
            raise WindowNotReady(f"sid={sid} 解析不到紫鸟账号：{type(exc).__name__}: {exc}") from exc
        if not shop_id:
            raise WindowNotReady(f"sid={sid} 解析不到紫鸟账号")
        return shop_id

    async def borrow(self, run_id: int, sid: str) -> Lease:
        shop_id = self.shop_of(sid)
        await self._reject_foreign(shop_id)
        lease_id = self._claim(run_id, shop_id)
        try:
            ref = await self.browser.open(shop_id)
        except asyncio.CancelledError:
            # 取消时窗口可能已经打开：结果未知，交催债人确认关闭，再原样抛出取消。
            self._settle(self._lease(lease_id), CLOSING,
                         f"店铺 {shop_id} 开窗期间被取消，窗口是否打开未知，等回收确认")
            raise
        except Exception as exc:
            raise await self._open_failed(lease_id, exc) from exc
        lease = self._lease(lease_id)
        now = self.clock()
        expires_at = now + self.lease_seconds
        with self.store.transaction():
            self.store.update("resource_info", lease["resource_id"], status=OPEN,
                              window_ref=ref, last_checked_at=now, error_message=None)
            self.store.update("resource_lease", lease["id"], status=ACTIVE, window_ref=ref,
                              acquired_at=now, expires_at=expires_at, error_message=None)
        return Lease(id=int(lease["id"]), run_id=run_id, shop_id=shop_id,
                     window_ref=ref, expires_at=expires_at)

    async def give_back(self, lease: Lease) -> None:
        row = self._lease(lease.id)
        if row["status"] not in (RETURNED, FAILED):
            await self._close(row, "give_back")

    async def reclaim(self) -> None:
        """催债人：CLOSING 重试关窗、到期 ACTIVE 回收；单个失败留 CLOSING，最后抛第一个原异常。"""
        rows = self.store.all(
            "SELECT * FROM resource_lease WHERE status=? OR (status=? AND expires_at<=?) ORDER BY id",
            (CLOSING, ACTIVE, self.clock()))
        failure: BaseException | None = None
        for row in rows:
            try:
                await self._close(row, "reclaim")
            except Exception as exc:
                if failure is None:
                    failure = exc
        if failure is not None:
            raise failure

    def status(self, lease_id: int) -> str:
        return self._lease(lease_id)["status"]

    async def _reject_foreign(self, shop_id: str) -> None:
        """开窗前关掉本子没有记录的残留窗口；残留只可能来自 AI 工具（用户 2026-11-18 确认）。"""
        try:
            refs = await self.browser.find_windows(shop_id)
        except Exception as exc:
            raise WindowNotReady(f"店铺 {shop_id} 窗口查询失败：{type(exc).__name__}: {exc}") from exc
        leases = self.store.all(
            "SELECT * FROM resource_lease WHERE shop_id=? AND status IN (?,?)",
            (shop_id, ACTIVE, CLOSING))
        known = {row["window_ref"] for row in leases if row["window_ref"]}
        foreign = [ref for ref in refs if ref not in known]
        pending = next((row for row in leases if not row["window_ref"]), None)
        if pending is not None and self._claimable(pending, refs):
            foreign = [ref for ref in foreign if ref != refs[0]]
        for ref in foreign:
            try:
                await self.browser.close(ref)
                observed = await self.browser.inspect(ref)
                if observed is not False:
                    raise RuntimeError(f"关闭后检查窗口 {ref} 返回 {observed!r}，未确认关闭")
            except Exception as exc:
                raise WindowNotReady(
                    f"店铺 {shop_id} 残留窗口关闭失败：{type(exc).__name__}: {exc}") from exc
            if self.log is not None:
                self.log("FOREIGN_CLOSED",
                         {"shop_id": shop_id, "window_ref": ref, "at": self.clock()})

    def _claimable(self, lease: dict, refs: list[str]) -> bool:
        """§6 认领：本租约没记窗口 ref、店铺 resource_info 为 CLOSING、且只有 1 个窗口。"""
        if lease["window_ref"] or len(refs) != 1:
            return False
        resource = self.store.one("SELECT status FROM resource_info WHERE shop_id=?",
                                  (lease["shop_id"],))
        return resource is not None and resource["status"] == CLOSING

    def _claim(self, run_id: int, shop_id: str) -> int:
        """容量与同店互斥在同一事务里判定，登 OPENING 租约；开窗在事务外。"""
        now = self.clock()
        with self.store.transaction():
            own = self.store.one("SELECT * FROM resource_lease WHERE run_id=? AND status IN (?,?,?)",
                                 (run_id, *OPEN_LEASES))
            if own is not None:
                raise WindowNotReady(f"执行 {run_id} 已持有店铺 {own['shop_id']} 的租约 {own['id']}，不能重复申请窗口")
            resource = self.store.one("SELECT * FROM resource_info WHERE shop_id=?", (shop_id,))
            if resource is not None and resource["status"] != CLOSED:
                raise WindowNotReady(f"店铺 {shop_id} 的窗口还在 {resource['status']}"
                                     f"（{resource['error_message'] or '占用中'}），确认关闭前不能再借")
            busy = int(self.store.one(
                "SELECT COUNT(*) AS n FROM resource_info WHERE status<>?", (CLOSED,))["n"])
            if busy >= self.capacity:
                raise WindowNotReady(f"窗口容量已满（{busy}/{self.capacity}），等回收后再借")
            if resource is None:
                rid = int(self.store.insert("resource_info", {
                    "shop_id": shop_id, "status": OPENING, "last_checked_at": now}))
            else:
                rid = int(resource["id"])
                self.store.update("resource_info", rid, status=OPENING, window_ref=None,
                                  last_checked_at=now, error_message=None)
            return int(self.store.insert("resource_lease", {
                "run_id": run_id, "shop_id": shop_id, "resource_id": rid,
                "status": OPENING, "requested_at": now}))

    async def _open_failed(self, lease_id: int, exc: BaseException) -> WindowNotReady:
        """开窗失败后再核一次：确认没有窗口才结 FAILED，否则交回收。"""
        lease = self._lease(lease_id)
        reason = f"店铺 {lease['shop_id']} 开窗失败：{type(exc).__name__}: {exc}"
        try:
            refs = await self.browser.find_windows(lease["shop_id"])
        except Exception as check:
            return self._open_failure(lease, CLOSING, f"{reason}；残留核验失败：{type(check).__name__}: {check}；窗口可能已打开，等回收确认关闭")
        if refs:
            return self._open_failure(lease, CLOSING, f"{reason}；店铺仍有窗口 {', '.join(refs)}，等回收确认关闭")
        return self._open_failure(lease, FAILED, reason)

    def _open_failure(self, lease: dict, status: str, message: str) -> WindowNotReady:
        self._settle(lease, status, message)
        return WindowNotReady(message)

    def _settle(self, lease: dict, status: str, message: str) -> None:
        """开窗未成交的落账：FAILED 释放容量，CLOSING 留给 reclaim。"""
        now = self.clock()
        with self.store.transaction():
            self.store.update("resource_info", lease["resource_id"],
                              status=CLOSED if status == FAILED else CLOSING, window_ref=None,
                              last_checked_at=now, error_message=message)
            self.store.update("resource_lease", lease["id"], status=status,
                              released_at=now if status == FAILED else None, error_message=message)

    async def _close(self, lease: dict, operation: str) -> None:
        self._mark(lease, CLOSING, f"{operation}：等待关窗确认")
        try:
            for ref in await self._closable(lease):
                await self.browser.close(ref)
                if await self.browser.inspect(ref) is not False:
                    raise RuntimeError(f"关闭后检查窗口 {ref} 未确认关闭")
            self._mark(lease, RETURNED, None)
        except BaseException as exc:
            self._mark(lease, CLOSING, f"{operation} 失败：{type(exc).__name__}: {exc}")
            raise

    async def _closable(self, lease: dict) -> list[str]:
        """只关本租约记录的窗口；没有 ref 时按 §6 认领唯一窗口，其余请人工处理。"""
        if lease["window_ref"]:
            return [lease["window_ref"]]
        refs = await self.browser.find_windows(lease["shop_id"])
        if not refs:
            return []
        if self._claimable(lease, refs):
            return refs
        raise RuntimeError(f"租约 {lease['id']} 没有窗口 ref，店铺 {lease['shop_id']} "
                           f"有窗口 {', '.join(refs)}；不是本子记录的不关，请人工处理")

    def _mark(self, lease: dict, status: str, message: str | None) -> None:
        now, returned = self.clock(), status == RETURNED
        with self.store.transaction():
            self.store.update("resource_info", lease["resource_id"],
                              status=CLOSED if returned else CLOSING,
                              window_ref=None if returned else lease["window_ref"],
                              last_checked_at=now, error_message=message)
            self.store.update("resource_lease", lease["id"], status=status,
                              released_at=now if returned else None, error_message=message)

    def _lease(self, lease_id: int) -> dict:
        row = self.store.one("SELECT * FROM resource_lease WHERE id=?", (int(lease_id),))
        if row is None:
            raise KeyError(lease_id)
        return row
