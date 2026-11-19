"""framework/runner.py + framework/scheduler.py 验收测试（任务 04）。依据 docs/framework-spec.md §5、§5a。
设计方提供：施工方不得修改断言，只能新增用例。store 夹具来自 conftest.py（已建 queue SCHEMA）。
"""
import asyncio
import json
import pathlib
import re
from datetime import datetime
from types import SimpleNamespace

import pytest

from agent_platform.framework.results import (Succeeded, Failed, NeedsReview, Item,
                                              WindowNotReady, Transient)
from agent_platform.framework.queue import DetailQueue
from agent_platform.framework.runner import Runner, Employee
from agent_platform.framework import scheduler as S

ROOT = pathlib.Path(__file__).resolve().parents[1] / "agent_platform"


# ---------------- 夹具 ----------------
class FakeWindows:
    def __init__(self):
        self.borrowed, self.returned = [], []
        self.borrow_exc = self.give_back_exc = None
        self.borrow_delay = 0

    def shop_of(self, sid):
        return "shop-" + sid

    async def borrow(self, run_id, sid):
        if self.borrow_delay:
            await asyncio.sleep(self.borrow_delay)
        if self.borrow_exc:
            raise self.borrow_exc
        lease = SimpleNamespace(id=len(self.borrowed) + 1, run_id=run_id,
                                shop_id=self.shop_of(sid), window_ref="w", expires_at=0)
        self.borrowed.append(lease)
        return lease

    async def give_back(self, lease):
        self.returned.append(lease)
        if self.give_back_exc:
            raise self.give_back_exc


async def _fast_sleep(_):
    await asyncio.sleep(0)


async def _no_pull(ctx):
    return []


def make(store, run, *, needs_window=True, pull=None, **kw):
    q = DetailQueue(store)
    w = FakeWindows()
    logs = []
    emp = Employee(key="emp", pull=pull or _no_pull, run=run, needs_window=needs_window)
    opts = dict(concurrency=5, detail_timeout=1.0, borrow_timeout=0.2, lease_seconds=60,
                pull_timeout=1.0, log=lambda a, c: logs.append((a, c)), sleep=_fast_sleep)
    opts.update(kw)
    return Runner(q, w, {"emp": emp}, **opts), q, w, logs


def go(r):
    async def _():
        await r.tick()
        await r.drain()
    asyncio.run(asyncio.wait_for(_(), 5))


def row(store, detail_id):
    return store.one("SELECT status, reason, window_waits, transient_rounds, next_at "
                     "FROM detail_task WHERE id=?", (detail_id,))


def add(q, key="a", sid="A", payload=None):
    return q.notify("emp", key, sid=sid, payload=payload or {})


# ---------------- 结算 ----------------
def test_R01_success(store):
    seen = {}

    async def run(item, ctx):
        seen["item"], seen["shop"] = item, ctx.shop_id
        return Succeeded("ok")
    r, q, w, _ = make(store, run)
    d = add(q, payload={"x": 1})
    go(r)
    assert row(store, d)["status"] == "SUCCEEDED"
    assert isinstance(seen["item"], Item) and seen["item"].business_key == "a"
    assert seen["item"].payload == {"x": 1} and seen["shop"] == "shop-A"
    assert len(w.borrowed) == 1 and len(w.returned) == 1


def test_R02_borrow_not_ready(store):
    called = []

    async def run(item, ctx):
        called.append(1)
        return Succeeded()
    r, q, w, _ = make(store, run)
    w.borrow_exc = WindowNotReady("店铺被占")
    d = add(q)
    go(r)
    got = row(store, d)
    assert got["status"] == "QUEUED" and got["window_waits"] == 1 and "店铺被占" in got["reason"]
    assert called == []


def test_R03_borrow_timeout_is_window(store):
    async def run(item, ctx):
        return Succeeded()
    r, q, w, _ = make(store, run, borrow_timeout=0.05)
    w.borrow_delay = 1
    d = add(q)
    go(r)
    got = row(store, d)
    assert got["status"] == "QUEUED" and got["window_waits"] == 1 and "超时" in got["reason"]


def test_R04_transient_requeue(store):
    async def run(item, ctx):
        raise Transient("TimeoutError: 领星超时")
    r, q, w, _ = make(store, run)
    d = add(q)
    go(r)
    got = row(store, d)
    assert got["status"] == "QUEUED" and got["transient_rounds"] == 1 and got["next_at"]
    assert len(w.returned) == 1


def test_R05_T11_plain_exception_failed(store):
    async def run(item, ctx):
        raise KeyError("asin")
    r, q, _, _ = make(store, run)
    d = add(q)
    go(r)
    got = row(store, d)
    assert got["status"] == "FAILED" and "KeyError" in got["reason"]


def test_R06_T10_submitted_then_error_needs_review(store):
    async def run(item, ctx):
        ctx.mark_submitted()
        raise ConnectionResetError("提交后断开")
    r, q, _, _ = make(store, run)
    d = add(q)
    go(r)
    assert row(store, d)["status"] == "NEEDS_REVIEW"


def test_R06b_submitted_then_transient_needs_review(store):
    async def run(item, ctx):
        ctx.mark_submitted()
        raise Transient("TimeoutError: 回读超时")
    r, q, _, _ = make(store, run)
    d = add(q)
    go(r)
    assert row(store, d)["status"] == "NEEDS_REVIEW"     # 提交后不回队尾，避免重复提交


def test_R07_detail_timeout(store):
    async def run(item, ctx):
        await asyncio.sleep(5)
    r, q, w, _ = make(store, run, detail_timeout=0.05)
    d = add(q)
    go(r)
    got = row(store, d)
    assert got["status"] == "FAILED" and "超时" in got["reason"]
    assert len(w.returned) == 1


def test_R07b_detail_timeout_after_submit(store):
    async def run(item, ctx):
        ctx.mark_submitted()
        await asyncio.sleep(5)
    r, q, _, _ = make(store, run, detail_timeout=0.05)
    d = add(q)
    go(r)
    assert row(store, d)["status"] == "NEEDS_REVIEW"


def test_R08_resume_after_submit_needs_review(store):
    called = []

    async def run(item, ctx):
        called.append(1)
        return Succeeded()
    r, q, _, _ = make(store, run)
    d = add(q)
    [c] = q.claim(5, lambda s: "shop-" + s)
    q.checkpoint(c.run_id, {"stage": 4, "_submitted": True})
    q.recover()                                            # 模拟提交后服务重启
    go(r)
    assert row(store, d)["status"] == "NEEDS_REVIEW" and called == []


def test_R09_progress_passed_to_ctx(store):
    seen = []

    async def run(item, ctx):
        seen.append(dict(ctx.progress))
        if ctx.progress.get("stage") == 1:
            return Succeeded()
        ctx.save_progress({"stage": 1})
        raise WindowNotReady("登录过期")
    r, q, _, _ = make(store, run)
    d = add(q)
    go(r)
    go(r)
    assert seen == [{}, {"stage": 1}]
    assert row(store, d)["status"] == "SUCCEEDED"


def test_R10_invalid_result_failed(store):
    async def run(item, ctx):
        return "OK"
    r, q, _, _ = make(store, run)
    d = add(q)
    go(r)
    got = row(store, d)
    assert got["status"] == "FAILED" and "不是三种结果" in got["reason"]


def test_R11_give_back_failure_keeps_result(store):
    async def run(item, ctx):
        return Succeeded()
    r, q, w, logs = make(store, run)
    w.give_back_exc = ConnectionRefusedError("紫鸟未响应")
    d = add(q)
    go(r)
    assert row(store, d)["status"] == "SUCCEEDED"
    assert any(a == "WINDOW_GIVE_BACK_FAILED" and "紫鸟未响应" in str(c) for a, c in logs)


def test_R12_no_window_employee(store):
    seen = {}

    async def run(item, ctx):
        seen["shop"] = ctx.shop_id
        return Succeeded()
    r, q, w, _ = make(store, run, needs_window=False)
    add(q)
    go(r)
    assert seen["shop"] is None and w.borrowed == []


def test_R13_concurrency(store):
    gate = asyncio.Event

    async def scenario():
        ev = gate()

        async def run(item, ctx):
            await ev.wait()
            return Succeeded()
        r, q, _, _ = make(store, run, concurrency=2)
        for k in "abc":
            q.notify("emp", k, sid=k.upper(), payload={})
        tasks = await r.tick()
        await asyncio.sleep(0.01)
        assert len(tasks) == 2 and len(q.snapshot("emp")["running"]) == 2
        ev.set()
        await r.drain()
    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_R14_timeout_config_checked(store):
    async def run(item, ctx):
        return Succeeded()
    with pytest.raises(ValueError):
        make(store, run, detail_timeout=50, borrow_timeout=20, lease_seconds=60)


def test_R16_cancel_leaves_running_and_returns_window(store):
    async def scenario():
        async def run(item, ctx):
            await asyncio.sleep(5)
        r, q, w, _ = make(store, run)
        d = add(q)
        tasks = await r.tick()
        await asyncio.sleep(0.01)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert row(store, d)["status"] == "RUNNING"      # 不是结果，留给 recover
        assert len(w.returned) == 1
    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_R17_rerun_clears_submitted(store):
    q = DetailQueue(store)
    d = add(q)
    [c] = q.claim(5, lambda s: "shop-" + s)
    q.checkpoint(c.run_id, {"stage": 2, "_submitted": True})
    q.finish(c.run_id, NeedsReview("要人核对"))
    q.rerun(d)                                             # 人工核对后重跑：去掉已提交标记
    assert q.checkpoint_of(d) == {"stage": 2}


def test_R18_claim_only_registered_employees(store):
    async def run(item, ctx):
        return Succeeded()
    r, q, _, _ = make(store, run)                          # runner 只注册了 emp
    q.notify("ghost", "g", sid="G", payload={})
    d = add(q)
    go(r)
    assert row(store, d)["status"] == "SUCCEEDED"
    ghost = store.one("SELECT status, attempts FROM detail_task WHERE employee_key='ghost'")
    assert ghost["status"] == "QUEUED" and ghost["attempts"] == 0


def test_R19_step_window_borrow(store):
    seen = []

    async def run(item, ctx):
        seen.append(ctx.shop_id)                           # 前几步不借窗
        ctx.save_progress({"stage": 1})
        async with ctx.window() as shop_id:                # 需要窗口时才借
            seen.append(shop_id)
            assert ctx.shop_id == "shop-A"
        assert ctx.shop_id is None                         # 块结束立即还窗
        return Succeeded()

    r, q, w, _ = make(store, run, needs_window=False)
    d = add(q)
    go(r)
    assert seen == [None, "shop-A"]
    assert len(w.borrowed) == 1 and len(w.returned) == 1
    assert row(store, d)["status"] == "SUCCEEDED"


def test_R19b_step_window_not_ready_keeps_checkpoint(store):
    async def run(item, ctx):
        ctx.save_progress({"stage": 1})
        async with ctx.window():
            return Succeeded()
        return Succeeded()

    r, q, w, _ = make(store, run, needs_window=False)
    w.borrow_exc = WindowNotReady("店铺被占")
    d = add(q)
    go(r)
    got = row(store, d)
    assert got["status"] == "QUEUED" and got["window_waits"] == 1
    assert q.checkpoint_of(d) == {"stage": 1}               # 确认点保留，下一拍接着跑


# ---------------- 员工级明细超时 ----------------
def make_with_employee_timeout(store, run, employee_timeout, **kw):
    q = DetailQueue(store)
    w = FakeWindows()
    logs = []
    emp = Employee(key="emp", pull=_no_pull, run=run, needs_window=False,
                   detail_timeout=employee_timeout)
    opts = dict(concurrency=5, detail_timeout=1.0, borrow_timeout=0.2, lease_seconds=60,
                pull_timeout=1.0, log=lambda a, c: logs.append((a, c)), sleep=_fast_sleep)
    opts.update(kw)
    return Runner(q, w, {"emp": emp}, **opts), q, w, logs


def test_R20_employee_detail_timeout(store):
    async def run(item, ctx):
        await asyncio.sleep(5)

    r, q, _, _ = make_with_employee_timeout(store, run, 0.05, detail_timeout=1.0)
    d = add(q)

    async def scenario():
        await r.tick()
        await asyncio.sleep(0.2)                           # 全局 1.0 秒，0.2 秒时已按员工 0.05 秒超时
        got = row(store, d)
        assert got["status"] == "FAILED" and "0.05" in got["reason"]
        await r.drain()
    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_R21_employee_timeout_config_checked(store):
    async def run(item, ctx):
        return Succeeded()

    with pytest.raises(ValueError, match="emp"):
        make_with_employee_timeout(store, run, 50, detail_timeout=1.0,
                                   borrow_timeout=20, lease_seconds=60)


def test_R22_global_detail_timeout_when_unset(store):
    async def run(item, ctx):
        await asyncio.sleep(5)

    r, q, _, _ = make_with_employee_timeout(store, run, None, detail_timeout=0.05)
    d = add(q)
    go(r)
    got = row(store, d)
    assert got["status"] == "FAILED" and "0.05" in got["reason"]


# ---------------- 拉取 ----------------
def test_P01_pull_notifies(store):
    async def pull(ctx):
        assert ctx.item is None and ctx.shop_id is None
        return [Item("a", "A", {"v": 1}), Item("b", "B", {"v": 2})]
    r, q, _, _ = make(store, None, pull=pull)
    res = asyncio.run(r.pull("emp"))
    assert isinstance(res, Succeeded)
    assert {d["business_key"] for d in q.snapshot("emp")["queued"]} == {"a", "b"}


def test_P02_pull_failure_no_retry(store):
    calls = []

    async def pull(ctx):
        calls.append(1)
        raise TimeoutError("智易飞 502")
    r, q, _, _ = make(store, None, pull=pull)
    d = add(q)                                             # 已有队列不受影响
    res = asyncio.run(r.pull("emp"))
    assert isinstance(res, Failed) and "智易飞" in res.reason and calls == [1]
    assert row(store, d)["status"] == "QUEUED"


def test_P03_pull_not_overlapping(store):
    async def scenario():
        ev = asyncio.Event()

        async def pull(ctx):
            await ev.wait()
            return []
        r, _, _, _ = make(store, None, pull=pull)
        first = asyncio.create_task(r.pull("emp"))
        await asyncio.sleep(0.01)
        second = await r.pull("emp")
        assert isinstance(second, Failed) and "尚未结束" in second.reason
        ev.set()
        assert isinstance(await first, Succeeded)
    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_P04_pull_bad_return_failed(store):
    async def pull(ctx):
        return "not-a-list"
    r, q, _, logs = make(store, None, pull=pull)
    res = asyncio.run(r.pull("emp"))
    assert isinstance(res, Failed) and "不是 Item 列表" in res.reason
    assert any(action == "PULL_FINISHED" for action, _ in logs)


# ---------------- 定时 ----------------
class FakeRunner:
    def __init__(self):
        self.calls = []

    async def pull(self, key):
        self.calls.append(key)
        return Succeeded(f"{key} ok")


class Clock:
    def __init__(self, t): self.t = t
    def __call__(self): return self.t


def ts(h, m, s=0):
    return datetime(2026, 11, 18, h, m, s).timestamp()


@pytest.fixture
def sched(store):
    for stmt in S.SCHEMA.split(";"):
        if stmt.strip():
            store.execute(stmt)
    clock, runner = Clock(ts(10, 29, 30)), FakeRunner()
    return S.Scheduler(store, runner, {"emp": "*/30 * * * *"}, clock=clock), runner, clock


def test_S01_fires_on_time(sched):
    s, runner, clock = sched
    clock.t = ts(10, 29, 50)
    asyncio.run(s.tick())
    assert runner.calls == []
    clock.t = ts(10, 30, 5)
    asyncio.run(s.tick())
    clock.t = ts(10, 31)
    asyncio.run(s.tick())
    assert runner.calls == ["emp"]
    last = s.last("emp")
    assert last["status"] == "SUCCEEDED" and "ok" in last["reason"] + last.get("evidence", "")


def test_S02_missed_slots_collapse(sched):
    s, runner, clock = sched
    clock.t = ts(13, 45)                                   # 停机错过 10:30–13:30 七个时刻
    asyncio.run(s.tick())
    asyncio.run(s.tick())
    assert runner.calls == ["emp"]                         # 只跑一次，不集中补跑


def test_S03_disabled_skips_and_no_catchup(sched):
    s, runner, clock = sched
    s.enabled = False
    clock.t = ts(10, 30, 5)
    asyncio.run(s.tick())
    s.enabled = True
    clock.t = ts(10, 40)
    asyncio.run(s.tick())
    assert runner.calls == []                              # 停用期间错过的不补跑


def test_S04_run_now_records_pull(sched):
    s, runner, _ = sched
    res = asyncio.run(s.run_now("emp"))                    # 手动拉取与定时一样落 pull_run
    assert isinstance(res, Succeeded) and runner.calls == ["emp"]
    last = s.last("emp")
    assert last["status"] == "SUCCEEDED"


def test_S05_auto_setting_persists(store, sched):
    s, runner, clock = sched
    s.enabled = False
    again = S.Scheduler(store, FakeRunner(), {"emp": "*/30 * * * *"}, clock=clock)
    assert again.enabled is False                          # 重启后读到同一个开关值


# ---------------- 静态边界 ----------------
def test_R99_static():
    for name, limit in (("runner.py", 220), ("scheduler.py", 120)):
        src = (ROOT / "framework" / name).read_text(encoding="utf-8")
        assert src.count("\n") <= limit, f"{name} 超过 {limit} 行"
        assert not re.search(r"except[^\n]*:\s*\n\s*(pass|\.\.\.)\s*$", src, re.M), f"{name} 吞异常"
        assert not re.search(r"from\s+\.\.(queueing|workqueue|resources|executions|employees)\b", src), \
            f"{name} 不许依赖旧执行引擎或员工"


def test_application_services_expose_timing_and_integrations():
    from agent_platform.application import Application
    from agent_platform.database import Store
    from agent_platform.settings.integrations import IntegrationSettings
    from agent_platform.settings.timing import TimingSettings

    store = Store(":memory:")
    try:
        app = Application(store, SimpleNamespace(browser=None, stores={}))
        assert isinstance(app.services.timing, TimingSettings)
        assert isinstance(app.services.integrations, IntegrationSettings)
    finally:
        store.close()


def test_manifest_invalid_detail_timeout_records_load_failure(tmp_path):
    from agent_platform.application import Application
    from agent_platform.database import Store

    employee = tmp_path / "erp_video"
    employee.mkdir()
    (employee / "manifest.json").write_text(json.dumps({
        "key": "erp_video", "name": "摄影需求对接员", "cron": "*/10 * * * *",
        "needs_window": False, "detail_timeout_seconds": "7200"}), encoding="utf-8")
    store = Store(":memory:")
    try:
        app = Application(store, SimpleNamespace(browser=None, stores={}),
                          employee_root=tmp_path)
        assert "erp_video" not in app.employees
        failed = store.one("SELECT action, content FROM system_log "
                           "WHERE action='EMPLOYEE_LOAD_FAILED'")
        assert failed is not None and "detail_timeout_seconds" in failed["content"]
    finally:
        store.close()
