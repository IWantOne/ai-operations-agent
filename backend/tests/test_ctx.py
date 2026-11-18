"""framework/ctx.py 验收测试（任务 03）。依据 docs/framework-spec.md §4。
设计方提供：施工方不得修改断言。另需通过 test_framework.py 中的 T08、T08b、T09、T09b。
"""
import asyncio
import pathlib
import re

import pytest

from agent_platform.framework.results import Transient
from agent_platform.framework.ctx import Ctx

ROOT = pathlib.Path(__file__).resolve().parents[1] / "agent_platform"


def make(**kw):
    waits = []

    async def sleep(s):
        waits.append(s)
    return Ctx.for_test(sleep=sleep, **kw), waits


def test_C01_retry_intervals():
    ctx, waits = make()
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 4:
            raise ConnectionResetError("reset")
        return 1
    assert asyncio.run(ctx.call(flaky, readonly=True)) == 1
    assert waits == [2, 5, 15]


def test_C02_transient_keeps_reason():
    ctx, _ = make()

    async def always():
        raise TimeoutError("领星超时")
    with pytest.raises(Transient) as e:
        asyncio.run(ctx.call(always, readonly=True))
    assert "领星超时" in str(e.value) and "TimeoutError" in str(e.value)


def test_C03_call_passes_args():
    ctx, _ = make()

    async def add(a, b, *, c):
        return a + b + c
    assert asyncio.run(ctx.call(add, 1, 2, c=3, readonly=True)) == 6


def test_C04_readonly_required():
    ctx, _ = make()

    async def f():
        return 1
    with pytest.raises(TypeError):
        asyncio.run(ctx.call(f))                      # 必须显式写 readonly，不许默认


def test_C05_submitted_flag():
    ctx, _ = make()
    assert ctx.submitted is False
    ctx.mark_submitted()
    assert ctx.submitted is True


def test_C06_progress_roundtrip():
    ctx, _ = make()
    assert ctx.progress == {}
    ctx.save_progress({"stage": "FRAMES"})
    assert ctx.progress == {"stage": "FRAMES"}


def test_C07_browser_delegates_to_tool():
    seen = []

    async def tool(name, **params):
        seen.append((name, params))
        return "ok"
    ctx, _ = make(tool=tool, shop_id="shop-A")
    assert asyncio.run(ctx.browser("goto", url="https://x")) == "ok"
    assert seen == [("browser.goto", {"url": "https://x", "shop_id": "shop-A"})]


def test_C08_browser_without_window():
    ctx, _ = make()
    with pytest.raises(RuntimeError):
        asyncio.run(ctx.browser("goto", url="https://x"))


def test_C09_log_collected():
    ctx, _ = make()
    ctx.log("step", {"a": 1})
    assert ctx.logs == [("step", {"a": 1})]


def test_C10_no_forbidden_access():
    src = (ROOT / "framework" / "ctx.py").read_text(encoding="utf-8")
    assert not re.search(r"from\s+\.(queue|window|runner)\b|import\s+sqlite3|database", src), \
        "ctx.py 只能依赖 results，不能碰队列、窗口、数据库"
    assert not re.search(r"except[^\n]*:\s*\n\s*pass", src)
    ctx, _ = make()
    for name in ("store", "queue", "window", "windows"):
        assert not hasattr(ctx, name), f"员工不应拿到 ctx.{name}"


# ---------- 任务 03b：续跑进度、提交标记落盘、logs 只在 for_test 收集 ----------

def test_C11_progress_seed():
    ctx, _ = make(progress={"stage": 3})
    assert ctx.progress == {"stage": 3}


def test_C12_mark_submitted_persists():
    written = []
    ctx = Ctx(checkpoint=written.append, progress={"stage": 2})
    ctx.mark_submitted()
    assert ctx.submitted is True
    assert written == [{"stage": 2, "_submitted": True}]
    resumed = Ctx(progress=written[-1])
    assert resumed.submitted is True


def test_C13_logs_only_for_test():
    seen = []
    prod = Ctx(log_writer=lambda action, content: seen.append((action, content)))
    prod.log("step", {"a": 1})
    assert seen == [("step", {"a": 1})]
    assert prod.logs is None
    test_ctx, _ = make()
    test_ctx.log("step", {"a": 1})
    assert test_ctx.logs == [("step", {"a": 1})]


def test_C14_submitted_not_revocable():
    written = []
    ctx = Ctx(checkpoint=written.append)
    ctx.mark_submitted()
    ctx.save_progress({"stage": 5})
    assert ctx.submitted is True
    assert written[-1] == {"stage": 5, "_submitted": True}
