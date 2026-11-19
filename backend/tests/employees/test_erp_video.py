"""erp_video 员工契约测试：pull、run 续跑、按步骤借窗、提交确认点、依赖与失败回写。"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_platform.database import Store
from agent_platform.employees.erp_video import client, repository
from agent_platform.employees.erp_video.pull import pull
from agent_platform.employees.erp_video.run import run
from agent_platform.employees.erp_video.video import artifacts, ledger, pipeline, preflight, reset
from agent_platform.employees.erp_video.video.steps import (
    s1_evidence, s2_storyboard, s3_frames, s4_submit, s5_clips, s6_package, s7_report)
from agent_platform.framework.ctx import Ctx
from agent_platform.framework.queue import DetailQueue
from agent_platform.framework.results import Failed, Item, Succeeded, WindowNotReady
from agent_platform.framework.runner import Employee, Runner

REQUIREMENT = "1001"
ASIN = "B0TEST"
SID = "-3"
VIDEO_TYPE = "主图视频"
TASK_ID = artifacts.work_id(SID, ASIN, "US", VIDEO_TYPE)
MODULES = {"s1_evidence": s1_evidence, "s2_storyboard": s2_storyboard, "s3_frames": s3_frames,
           "s4_submit": s4_submit, "s5_clips": s5_clips, "s6_package": s6_package,
           "s7_report": s7_report}


class FakeTiming:
    def read(self):
        return {"video_generation_wait_seconds": 60, "erp_upload_timeout_seconds": 30,
                "erp_timeout_seconds": 5}


class FakeIntegrations:
    def read(self, provider):
        assert provider == "effiseller"
        return {"base_url": "https://erp.example", "app_id": "id", "app_secret": "secret"}


class Lease:
    def __init__(self, shop_id):
        self.shop_id = shop_id
        self.id = 1


class FakePath:
    """步骤用到的内存路径：测试不写真实文件，也不打开窗口。"""

    def __init__(self, text="", is_file=False):
        self.text = text
        self.file = is_file
        self.children = {}

    def __truediv__(self, name):
        return self.children.setdefault(name, FakePath())

    def is_file(self):
        return self.file

    def write_text(self, text, encoding=None):
        self.text = text
        self.file = True

    def read_text(self, encoding=None):
        return self.text

    def unlink(self, missing_ok=False):
        self.file = False

    def __str__(self):
        return "fake-path"


class FakeFolder(FakePath):
    def __init__(self, storyboard=""):
        super().__init__()
        self.children["storyboard.json"] = FakePath(storyboard, True)
        self.children["api-start"] = FakePath()


@pytest.fixture(autouse=True)
def no_real_video_dir(monkeypatch):
    monkeypatch.setattr(artifacts, "BASE", Path("no-such-video-base"))


@pytest.fixture
def db():
    store = Store(":memory:")
    try:
        yield store
    finally:
        store.close()


def seed(db, **changes):
    values = {
        "requirement_id": REQUIREMENT, "asin": ASIN, "site": "US", "country": "美国",
        "video_type": VIDEO_TYPE, "video_ratio": "16:9", "store_sid": SID,
        "store_name": "测试店", "fingerprint": "fp-1", "status": "PENDING",
        "reason": "", "video_url": "", "storage_key": "", "evidence": "",
        "pulled_at": 1.0, "updated_at": 1.0,
    }
    values.update(changes)
    return db.insert("erp_video_requirement", values)


def item():
    return Item(business_key=REQUIREMENT, sid=SID, payload={
        "asin": ASIN, "site": "US", "video_type": VIDEO_TYPE,
        "requirement_id": REQUIREMENT})


async def _sleep(_):
    return None


def context(db, *, progress=None, borrow=None, give_back=None, script=None,
            debug_port=None, shop_id=None, already_borrowed=False):
    return Ctx.for_test(
        sleep=_sleep,
        services=SimpleNamespace(store=db, timing=FakeTiming(), integrations=FakeIntegrations()),
        progress=progress, borrow=borrow, give_back=give_back, script=script,
        debug_port=debug_port, shop_id=shop_id, already_borrowed=already_borrowed)


def row(**changes):
    values = {"id": REQUIREMENT, "asin": ASIN.lower(), "site": "美国", "country": "美国",
              "videoType": VIDEO_TYPE, "videoRatio": "16:9", "storeSid": SID,
              "storeName": "测试店", "completionStatus": "未开始"}
    values.update(changes)
    return values


def patch_pipeline(monkeypatch, events, fail=None, inside=None):
    monkeypatch.setattr(preflight, "check", lambda start: [])

    def make(name):
        async def step(ctx, task):
            if inside is not None:
                inside(name, ctx)
            events.append(name)
            if name == fail:
                return {"ok": False, "reason": "模拟失败"}
            if name == "s1_evidence":
                return {"ok": True, "task": {}, "facts": {}}
            if name == "s7_report":
                return {"ok": True, "task": {"videoUrl": "https://cdn.example/final.mp4"}}
            return {"ok": True, "task": {}}
        return step

    for name, module in MODULES.items():
        monkeypatch.setattr(module, "run", make(name))


def borrows(holder, fail_at=None):
    async def borrow():
        holder["calls"] += 1
        if fail_at is not None and holder["calls"] == fail_at:
            raise WindowNotReady("借不到窗口")
        return Lease("shop-1")

    async def give_back(lease):
        holder["given"].append(lease.shop_id)

    return borrow, give_back


# ---------- pull ----------

def test_pull_returns_item(db, monkeypatch):
    monkeypatch.setattr(client, "build", lambda services: object())
    monkeypatch.setattr(client, "pending", lambda erp: [row()])

    items = asyncio.run(pull(context(db)))

    assert items == [Item(business_key=REQUIREMENT, sid=SID, payload={
        "asin": ASIN, "site": "US", "video_type": VIDEO_TYPE,
        "requirement_id": REQUIREMENT})]
    saved = repository.by_requirement(db, REQUIREMENT)
    assert saved["status"] == "PENDING" and saved["fingerprint"]


def test_pull_marks_revoked_and_returns_nothing(db, monkeypatch):
    seed(db, requirement_id="old")
    monkeypatch.setattr(client, "build", lambda services: object())
    monkeypatch.setattr(client, "pending", lambda erp: [])

    assert asyncio.run(pull(context(db))) == []
    saved = repository.by_requirement(db, "old")
    assert saved["status"] == "REVOKED"


# ---------- run ----------

def test_resume_from_clips_runs_only_s5_to_s7(db, monkeypatch):
    seed(db)
    events = []
    patch_pipeline(monkeypatch, events)
    holder = {"calls": 0, "given": []}
    borrow, give_back = borrows(holder)
    progress = {"stage": "CLIPS", "task": {
        "task_id": TASK_ID, "sid": SID, "asin": ASIN, "site": "US",
        "requirement_id": REQUIREMENT, "conversationId": "conv-1"}}
    ctx = context(db, progress=progress, borrow=borrow, give_back=give_back)

    result = asyncio.run(run(item(), ctx))

    assert isinstance(result, Succeeded) and "https://cdn.example/final.mp4" in result.evidence
    assert events == ["s5_clips", "s6_package", "s7_report"]
    assert holder["calls"] == 1 and holder["given"] == ["shop-1"]


def test_s2_and_s3_do_not_borrow_a_window(db, monkeypatch):
    seed(db)
    events = []
    holder = {"calls": 0, "given": []}

    def inside(name, ctx):
        if name in {"s1_evidence", "s2_storyboard", "s3_frames"}:
            assert ctx.shop_id == ("shop-1" if name == "s1_evidence" else None)
        if name in {"s2_storyboard", "s3_frames"}:
            assert holder["calls"] == 1

    patch_pipeline(monkeypatch, events, inside=inside)
    borrow, give_back = borrows(holder)
    ctx = context(db, borrow=borrow, give_back=give_back)

    result = asyncio.run(run(item(), ctx))

    assert isinstance(result, Succeeded)
    assert holder["calls"] == 2  # s1 一次；s4+s5 共用一个块
    assert events == list(MODULES)


def test_s4_marks_submitted_before_script(db, monkeypatch):
    seed(db)
    folder = FakeFolder(json.dumps({"scenes": []}))
    monkeypatch.setattr(artifacts, "task_dir", lambda task_id: folder)
    monkeypatch.setattr(artifacts, "absolute", lambda task_id, name: folder / name)
    monkeypatch.setattr(artifacts, "frame_path", lambda task_id, no: FakePath(is_file=True))
    monkeypatch.setattr(artifacts, "relative", lambda task_id, path: "frame.png")
    monkeypatch.setattr(artifacts, "digest", lambda path: "sha")
    for no in range(1, 10):
        ledger.settle(db, TASK_ID, no, ledger.FRAME, "DONE", "frame.png", "sha")

    task = {"task_id": TASK_ID, "sid": SID, "asin": ASIN, "site": "US",
            "ratio": "16:9", "video_type": VIDEO_TYPE, "requirement_id": REQUIREMENT,
            "storyboard": "storyboard.json"}
    seen = {}

    async def script(argv, **options):
        seen["submitted"] = ctx.submitted
        folder.children["direct-submit.json"].write_text(
            json.dumps({"conversationId": "conv-1", "projectId": "p"}))
        return {"returncode": 0}

    async def port(_shop):
        return 9333

    ctx = context(db, script=script, debug_port=port, shop_id="shop-1")
    result = asyncio.run(s4_submit.run(ctx, task))

    assert result["ok"], result
    assert result["task"]["conversationId"] == "conv-1"
    assert seen["submitted"] is True
    assert ctx.submitted is True


def test_preflight_missing_dependency_is_failed_and_written_back(db, monkeypatch):
    seed(db)
    monkeypatch.setattr(preflight, "check", lambda start: ["ffmpeg 不可用"])
    written = []
    monkeypatch.setattr(client, "build", lambda services: object())
    monkeypatch.setattr(client, "fail", lambda erp, rid, text: written.append((rid, text)))
    ctx = context(db)

    result = asyncio.run(run(item(), ctx))

    assert isinstance(result, Failed)
    assert result.reason == "缺少依赖：ffmpeg 不可用"
    assert written == [(REQUIREMENT, "缺少依赖：ffmpeg 不可用")]


def test_s4_window_unavailable_raises_and_keeps_s3_checkpoint(db, monkeypatch):
    seed(db)
    events = []
    patch_pipeline(monkeypatch, events)
    holder = {"calls": 0, "given": []}
    borrow, give_back = borrows(holder, fail_at=2)
    ctx = context(db, borrow=borrow, give_back=give_back)

    with pytest.raises(WindowNotReady):
        asyncio.run(run(item(), ctx))

    assert events == ["s1_evidence", "s2_storyboard", "s3_frames"]
    assert ctx.progress["stage"] == "SUBMITTED"
    assert "_submitted" not in ctx.progress


def test_empty_progress_ignores_existing_storyboard_and_reruns_s1_s2(db, monkeypatch):
    seed(db)
    events = []
    patch_pipeline(monkeypatch, events)
    holder = {"calls": 0, "given": []}
    borrow, give_back = borrows(holder)
    cleared = []
    monkeypatch.setattr(artifacts, "task_dir", lambda task_id: FakeFolder("{\"stale\": true}"))
    monkeypatch.setattr(reset, "reset", lambda store, task_id, asin, site: cleared.append(task_id))

    result = asyncio.run(run(item(), context(db, borrow=borrow, give_back=give_back)))

    assert isinstance(result, Succeeded)
    assert cleared == [TASK_ID]
    assert "s1_evidence" in events and "s2_storyboard" in events


def test_submitted_failure_becomes_needs_review(db, monkeypatch):
    seed(db)
    written = []
    monkeypatch.setattr(client, "build", lambda services: object())
    monkeypatch.setattr(client, "fail", lambda erp, rid, text: written.append((rid, text)))

    async def fail_after_submit(ctx, task):
        ctx.mark_submitted()
        raise RuntimeError("提交后失败")

    monkeypatch.setattr(pipeline, "generate", fail_after_submit)

    queue = DetailQueue(db)
    queue.notify("erp_video", REQUIREMENT, sid=SID, payload={})

    class Windows:
        def shop_of(self, sid):
            return sid

        async def borrow(self, run_id, sid):
            return Lease("shop-1")

        async def give_back(self, lease):
            return None

    employee = Employee(key="erp_video", pull=lambda ctx: [], run=run, needs_window=False)
    runner = Runner(queue, Windows(), {"erp_video": employee}, concurrency=1,
                    detail_timeout=5, borrow_timeout=1, lease_seconds=100, pull_timeout=5,
                    services=SimpleNamespace(store=db, timing=FakeTiming(),
                                             integrations=FakeIntegrations()))

    async def go():
        await runner.tick()
        await runner.drain()

    asyncio.run(go())
    detail = db.one("SELECT status,reason FROM detail_task WHERE business_key=?", (REQUIREMENT,))
    assert detail["status"] == "NEEDS_REVIEW"
    assert written == []  # NeedsReview 不回写 ERP


def test_pipeline_imports_and_has_no_mojibake():
    text = Path(pipeline.__file__).read_text(encoding="utf-8")
    assert not any(char in text for char in "鐢锛銆")
