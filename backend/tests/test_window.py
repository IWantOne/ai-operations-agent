"""framework/window.py 验收测试（任务 02）。依据 docs/framework-spec.md §3。
设计方提供：施工方不得修改断言。store 夹具来自 conftest.py（任务 01 提供）。
"""
import asyncio
import pathlib
import re

import pytest

from agent_platform.framework.results import WindowNotReady
from agent_platform.framework import window as W

ROOT = pathlib.Path(__file__).resolve().parents[1] / "agent_platform"


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


class FakeBrowser:
    """模拟紫鸟：open 返回窗口 ref；close 后 inspect 返回 False。"""
    def __init__(self):
        self.open_refs = {}          # ref -> shop
        self.foreign = set()         # 不是工作台开的窗口所在店铺
        self.fail_close = False
        self.opened = 0

    async def open(self, shop_id):
        if shop_id in self.foreign:
            raise RuntimeError(f"店铺 {shop_id} 窗口已在运行，归属未经工作台确认")
        self.opened += 1
        ref = f"win-{shop_id}-{self.opened}"
        self.open_refs[ref] = shop_id
        return ref

    async def close(self, ref):
        if self.fail_close:
            raise ConnectionRefusedError("紫鸟客户端未响应")
        self.open_refs.pop(ref, None)

    async def inspect(self, ref):
        return ref in self.open_refs

    async def find_windows(self, shop_id):
        refs = [r for r, s in self.open_refs.items() if s == shop_id]
        return refs + (["foreign"] if shop_id in self.foreign else [])


def resolve(sid):
    if sid.startswith("bad"):
        raise KeyError(f"sid={sid} 没有绑定")
    return "shop-" + sid


@pytest.fixture
def env(store):
    for stmt in W.SCHEMA.split(";"):
        if stmt.strip():
            store.execute(stmt)
    browser, clock = FakeBrowser(), Clock()
    pool = W.WindowPool(store, browser, capacity=2, resolve=resolve, lease_seconds=600, clock=clock)
    return pool, browser, clock


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 2))     # 任何等待循环都会在 2 秒内暴露


def test_W01_borrow_ok(env):
    pool, browser, _ = env
    lease = run(pool.borrow(1, "A"))
    assert lease.shop_id == "shop-A" and lease.window_ref
    assert pool.status(lease.id) == "ACTIVE"
    assert browser.opened == 1


def test_W02_same_shop_busy_no_wait(env):
    pool, _, _ = env
    run(pool.borrow(1, "A"))
    with pytest.raises(WindowNotReady):
        run(pool.borrow(2, "A"))


def test_W03_capacity_full(env):
    pool, _, _ = env
    run(pool.borrow(1, "A"))
    run(pool.borrow(2, "B"))
    with pytest.raises(WindowNotReady):
        run(pool.borrow(3, "C"))


def test_W04_foreign_window_closed(env):
    pool, browser, _ = env
    logs = []
    pool.log = lambda action, content: logs.append((action, content))
    browser.open_refs["residual-1"] = "shop-A"        # 库里没有记录的残留窗口
    lease = run(pool.borrow(1, "A"))
    assert lease.shop_id == "shop-A" and lease.window_ref
    assert "residual-1" not in browser.open_refs      # 残留窗口被关闭并核验
    assert [action for action, _ in logs] == ["FOREIGN_CLOSED"]
    assert logs[0][1]["shop_id"] == "shop-A" and logs[0][1]["window_ref"] == "residual-1"
    assert set(logs[0][1]) == {"shop_id", "window_ref", "at"}


def test_W05_give_back_frees(env):
    pool, _, _ = env
    lease = run(pool.borrow(1, "A"))
    run(pool.give_back(lease))
    assert pool.status(lease.id) == "RETURNED"
    run(pool.borrow(2, "A"))                          # 同店铺可再借


def test_W06_close_fail_not_swallowed(env):
    pool, browser, _ = env
    lease = run(pool.borrow(1, "A"))
    browser.fail_close = True
    with pytest.raises(ConnectionRefusedError):
        run(pool.give_back(lease))
    assert pool.status(lease.id) == "CLOSING"
    with pytest.raises(WindowNotReady):
        run(pool.borrow(2, "A"))                      # 没确认关闭不能叫下一个


def test_W07_reclaim_closing(env):
    pool, browser, _ = env
    lease = run(pool.borrow(1, "A"))
    browser.fail_close = True
    with pytest.raises(ConnectionRefusedError):
        run(pool.give_back(lease))
    browser.fail_close = False
    run(pool.reclaim())
    assert pool.status(lease.id) == "RETURNED"


def test_W08_reclaim_expired(env):
    pool, _, clock = env
    lease = run(pool.borrow(1, "A"))
    clock.t += 601
    run(pool.reclaim())
    assert pool.status(lease.id) == "RETURNED"


def test_W09_unknown_sid(env):
    pool, _, _ = env
    with pytest.raises(WindowNotReady) as e:
        pool.shop_of("bad-1")
    assert "bad-1" in str(e.value)


def test_W10_open_failure_keeps_reason(env):
    pool, browser, _ = env

    async def boom(shop_id):
        raise TimeoutError("开窗超时")
    browser.open = boom
    with pytest.raises(WindowNotReady) as e:
        run(pool.borrow(1, "A"))
    assert "开窗超时" in str(e.value)


def test_W11_no_wait_loop_in_source():
    src = (ROOT / "framework" / "window.py").read_text(encoding="utf-8")
    assert not re.search(r"while[^\n]*:\s*\n(?:[^\n]*\n){0,3}?[^\n]*sleep\(", src), "window.py 不许有等待循环"
    assert not re.search(r"except[^\n]*:\s*\n\s*pass", src), "window.py 不许吞异常"
    assert not re.search(r"from\s+\.(queue|ctx|runner)\b", src), "window.py 不许依赖 queue/ctx/runner"


def test_W12_cancel_during_open_keeps_closing(env):
    """spec §3 补第 3 条：开窗期间被取消，结果未知 → CLOSING 交 reclaim，原样抛 CancelledError。"""
    pool, browser, _ = env

    async def cancelled(shop_id):
        raise asyncio.CancelledError()

    browser.open = cancelled
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(pool.borrow(1, "A"))
    assert browser.opened == 0
    row = pool.store.one("SELECT status FROM resource_lease")
    assert row["status"] == "CLOSING"


def test_W13_reclaim_claims_cancelled_window(env):
    """spec §3 补第 6 条：取消后窗口 ref 未知，reclaim 认领唯一窗口并关掉。"""
    pool, browser, _ = env

    async def cancelled_after_open(shop_id):
        browser.opened += 1
        ref = f"win-{shop_id}-{browser.opened}"
        browser.open_refs[ref] = shop_id
        raise asyncio.CancelledError()

    browser.open = cancelled_after_open
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(pool.borrow(1, "A"))
    assert list(browser.open_refs)                    # 窗口确实打开了，但没记到租约上
    with pytest.raises(WindowNotReady) as busy:
        run(pool.borrow(2, "A"))                      # 认领规则下不算非工作台窗口
    assert "请人工关闭" not in str(busy.value)
    run(pool.reclaim())
    assert not browser.open_refs
    assert pool.status(1) == "RETURNED"


def test_W14_foreign_close_failure_no_lease(env):
    """spec §3 补第 1 条：残留窗口关不掉 → 不建租约，抛 WindowNotReady。"""
    pool, browser, _ = env
    browser.open_refs["residual-1"] = "shop-A"
    browser.fail_close = True
    with pytest.raises(WindowNotReady) as e:
        run(pool.borrow(1, "A"))
    assert "残留窗口关闭失败" in str(e.value)
    assert browser.opened == 0
    assert pool.store.one("SELECT COUNT(*) AS n FROM resource_lease")["n"] == 0
    assert pool.store.one("SELECT COUNT(*) AS n FROM resource_info")["n"] == 0
    assert "residual-1" in browser.open_refs          # 没关掉就留着，等人处理
