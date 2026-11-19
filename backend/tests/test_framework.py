"""framework 验收测试。依据 docs/framework-spec.md §7。
本文件由设计方提供：施工方不得修改断言；只允许在 conftest.py 里实现 store 夹具。
"""
import ast
import asyncio
import pathlib
import re

import pytest

from agent_platform.framework.results import (Succeeded, Failed, NeedsReview,
                                              WindowNotReady, Transient, is_transient)
from agent_platform.framework.queue import DetailQueue

ROOT = pathlib.Path(__file__).resolve().parents[1] / "agent_platform"


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def q(store, clock):            # store 夹具在 conftest.py：空的内存库，已建表
    return DetailQueue(store, clock=clock)


def shop(sid):                  # 测试里 sid 前缀即店铺
    return sid.split("-")[0]


def add(q, n, sid="A"):
    return [q.notify("emp", f"k{i}", sid=f"{sid}-{i}" if sid == "*" else sid, payload={"i": i}) for i in range(n)]


# ---------- 并发 ----------
def test_T01_global_limit(q):
    for i in range(8):
        q.notify("emp", f"k{i}", sid=f"S{i}", payload={})
    assert len(q.claim(5, shop)) == 5
    assert len(q.claim(5, shop)) == 0


def test_T02_same_shop_serial(q):
    q.notify("emp", "a", sid="A", payload={})
    q.notify("emp", "b", sid="A", payload={})
    q.notify("emp", "c", sid="B", payload={})
    got = q.claim(5, shop)
    assert sorted(c.business_key for c in got) == ["a", "c"]


# ---------- 通知 ----------
def test_T03_notify_dedupe(q):
    a = q.notify("emp", "a", sid="A", payload={"v": 1})
    b = q.notify("emp", "a", sid="A", payload={"v": 1})
    assert a == b
    assert len(q.snapshot("emp")["queued"]) == 1


def test_T04_running_change_requeues_after(q):
    q.notify("emp", "a", sid="A", payload={"v": 1})
    [c] = q.claim(5, shop)
    q.notify("emp", "a", sid="A", payload={"v": 2})
    q.finish(c.run_id, Succeeded())
    [c2] = q.claim(5, shop)
    assert c2.payload == {"v": 2}


def test_T05_failed_not_auto_rerun(q):
    q.notify("emp", "a", sid="A", payload={"v": 1})
    [c] = q.claim(5, shop)
    q.finish(c.run_id, Failed("x"))
    q.notify("emp", "a", sid="A", payload={"v": 2})
    assert q.claim(5, shop) == []


# ---------- 回队尾 ----------
def test_T06_window_not_ready(q):
    q.notify("emp", "a", sid="A", payload={})
    q.notify("emp", "b", sid="B", payload={})
    c = q.claim(1, shop)[0]
    q.requeue(c.run_id, kind="WINDOW", reason="窗口被占")
    nxt = q.claim(1, shop)
    assert nxt[0].business_key == "b"                 # 名额立即让出，别人先跑
    snap = {d["business_key"]: d for d in q.snapshot("emp")["queued"]}
    assert snap["a"]["window_waits"] == 1
    assert snap["a"]["reason"] == "窗口被占"


def test_T07_transient_rounds(q, clock):
    q.notify("emp", "a", sid="A", payload={})
    for wait in (60, 300, 900):
        [c] = q.claim(5, shop)
        q.requeue(c.run_id, kind="TRANSIENT", reason="领星超时")
        assert q.claim(5, shop) == []                 # next_at 未到
        clock.t += wait
    [c] = q.claim(5, shop)
    q.requeue(c.run_id, kind="TRANSIENT", reason="领星超时")
    last = q.snapshot("emp")["recent"][0]
    assert last["status"] == "FAILED"
    assert "已自动重试" in last["reason"]


# ---------- ctx.call ----------
class Flaky:
    def __init__(self, fails, exc=TimeoutError): self.left, self.exc, self.calls = fails, exc, 0
    async def __call__(self):
        self.calls += 1
        if self.left:
            self.left -= 1
            raise self.exc("timed out")
        return "ok"


def ctx_for_test():
    from agent_platform.framework.ctx import Ctx          # 任务 03 才实现；放在函数内，不影响其他测试收集
    return Ctx.for_test(sleep=lambda s: asyncio.sleep(0))   # 施工方实现：无窗口、无库的测试用 ctx


def test_T08_readonly_retry():
    fn = Flaky(3)
    assert asyncio.run(ctx_for_test().call(fn, readonly=True)) == "ok"
    assert fn.calls == 4


def test_T08b_readonly_exhausted_raises_transient():
    fn = Flaky(9)
    with pytest.raises(Transient):
        asyncio.run(ctx_for_test().call(fn, readonly=True))
    assert fn.calls == 4


def test_T09_write_no_retry():
    fn = Flaky(1)
    with pytest.raises(TimeoutError):
        asyncio.run(ctx_for_test().call(fn, readonly=False))
    assert fn.calls == 1


def test_T09b_non_transient_not_retried():
    fn = Flaky(1, exc=ValueError)
    with pytest.raises(ValueError):
        asyncio.run(ctx_for_test().call(fn, readonly=True))
    assert fn.calls == 1


def test_is_transient_list():
    class Http(Exception):
        def __init__(self, s): self.status = s
    assert is_transient(TimeoutError()) and is_transient(ConnectionResetError())
    assert is_transient(Http(502)) and is_transient(Http(504))
    assert not is_transient(Http(404)) and not is_transient(ValueError())


# ---------- runner 结算（T10/T11 由 runner 测试，见 test_runner.py，施工方按 spec §5 补齐） ----------

# ---------- 结果词表 ----------
def test_T12_only_three_results(q):
    q.notify("emp", "a", sid="A", payload={})
    [c] = q.claim(5, shop)
    with pytest.raises(TypeError):
        q.finish(c.run_id, "BLOCKED")


def test_T13_rerun(q):
    q.notify("emp", "a", sid="A", payload={})
    [c] = q.claim(5, shop)
    q.finish(c.run_id, NeedsReview("要人看"))
    did = c.detail_id
    q.rerun(did)
    [c2] = q.claim(5, shop)
    assert c2.run_id != c.run_id
    q.finish(c2.run_id, Succeeded())
    with pytest.raises(ValueError):
        q.rerun(did)                                  # 成功的不能重跑


def test_T14_recover(q):
    q.notify("emp", "a", sid="A", payload={})
    q.notify("emp", "b", sid="B", payload={})
    [c] = q.claim(1, shop)
    q.checkpoint(c.run_id, {"stage": 3})
    assert q.recover() == 1
    [again] = q.claim(1, shop)
    assert again.business_key == "a"                  # 回队首
    assert q.checkpoint_of(again.detail_id) == {"stage": 3}


# ---------- 静态边界 ----------
def _py(path):
    return [p for p in path.rglob("*.py") if "__pycache__" not in p.parts]


def test_T16_employee_imports():
    bad = []
    for p in _py(ROOT / "employees"):
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and \
               re.search(r"(framework\.(queue|window|runner)|database|queueing|resources|workqueue)", node.module):
                bad.append(f"{p.relative_to(ROOT)}: {node.module}")
    assert not bad, "员工越界 import：\n" + "\n".join(bad)


def test_T17_employee_contract():
    import importlib, inspect
    missing = []
    for d in sorted((ROOT / "employees").iterdir()):
        if not (d / "manifest.json").is_file():
            continue
        for mod, fn, params in (("pull", "pull", ["ctx"]), ("run", "run", ["item", "ctx"])):
            try:
                f = getattr(importlib.import_module(f"agent_platform.employees.{d.name}.{mod}"), fn)
                assert inspect.iscoroutinefunction(f)
                assert list(inspect.signature(f).parameters) == params
            except Exception as exc:
                missing.append(f"{d.name}.{mod}.{fn}: {type(exc).__name__}: {exc}")
    assert not missing, "\n".join(missing)


def test_T18_no_swallow():
    pat = re.compile(r"except[^\n]*:\s*\n\s*(pass|\.\.\.)\s*$", re.M)
    hits = [str(p.relative_to(ROOT)) for p in _py(ROOT) if pat.search(p.read_text(encoding="utf-8", errors="ignore"))]
    assert not hits, "吞异常：\n" + "\n".join(hits)


# ---------- 任务 01b：回队尾保留批次、sid 解析失败只影响一条 ----------
def test_T19_transient_keeps_batch_and_checkpoint(q, store, clock):
    q.notify("emp", "a", sid="A", payload={})
    [c] = q.claim(5, shop)
    q.checkpoint(c.run_id, {"stage": 2})
    q.requeue(c.run_id, kind="TRANSIENT", reason="领星超时")
    batch = store.one("SELECT * FROM detail_run WHERE id=?", (c.run_id,))
    assert batch["status"] == "REQUEUED"              # 批次保留，不删
    clock.t += 60
    [again] = q.claim(5, shop)
    assert q.checkpoint_of(again.detail_id) == {"stage": 2}


def test_T20_shop_of_error_requeues_one(q):
    def bad_shop(sid):
        if sid == "BAD":
            raise WindowNotReady("sid 解析失败")
        return sid.split("-")[0]

    q.notify("emp", "bad", sid="BAD", payload={})
    q.notify("emp", "good", sid="GOOD", payload={})
    [got] = q.claim(5, bad_shop)
    assert got.business_key == "good"                 # 后面的明细照常领
    snap = {d["business_key"]: d for d in q.snapshot("emp")["queued"]}
    assert snap["bad"]["window_waits"] == 1
    assert snap["bad"]["reason"] == "sid 解析失败"


def test_T21_new_round_ignores_old_checkpoint(q, clock):
    q.notify("emp", "a", sid="A", payload={"v": 1})
    [c] = q.claim(5, shop)
    q.checkpoint(c.run_id, {"stage": 9})
    q.finish(c.run_id, Succeeded())
    assert q.checkpoint_of(c.detail_id) == {"stage": 9}      # 老批次上确实有确认点
    q.notify("emp", "a", sid="A", payload={"v": 2})          # 新一轮
    [again] = q.claim(5, shop)
    assert again.payload == {"v": 2}
    assert q.checkpoint_of(again.detail_id) == {}            # 不继承上一轮


# ---------- 任务 05：员工不许引用框架表 ----------
FRAMEWORK_TABLES = ("detail_task", "detail_run", "resource_lease", "resource_info", "pull_run")


def test_T22_employee_no_framework_tables():
    hits = []
    for path in _py(ROOT / "employees"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for table in FRAMEWORK_TABLES:
            if re.search(rf"\b{table}\b", text):
                hits.append(f"{path.relative_to(ROOT)}: {table}")
    assert not hits, "员工代码引用框架表：\n" + "\n".join(hits)


def test_T23_counts_and_attention(q, clock):
    q.notify("emp", "ok", sid="A", payload={})
    [done] = q.claim(5, shop)
    q.finish(done.run_id, Succeeded())
    q.notify("emp", "bad", sid="B", payload={})
    [failed] = q.claim(5, shop)
    q.finish(failed.run_id, Failed("x"))
    q.notify("emp", "review", sid="C", payload={})
    [review] = q.claim(5, shop)
    q.finish(review.run_id, NeedsReview("y"))
    q.notify("emp", "waiting", sid="D", payload={})
    q.notify("other", "waiting", sid="E", payload={})
    snap = q.snapshot()
    assert snap["counts"]["emp"] == {"QUEUED": 1, "RUNNING": 0, "SUCCEEDED_TODAY": 1,
                                     "FAILED": 1, "NEEDS_REVIEW": 1}
    assert [row["business_key"] for row in snap["attention"]] == ["review", "bad"]
    assert all(row["updated_at"] and row["last_result"] for row in snap["attention"])
    clock.t += 86400
    assert q.snapshot("emp")["counts"]["emp"]["SUCCEEDED_TODAY"] == 0
