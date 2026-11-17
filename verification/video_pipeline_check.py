"""离线校验摄影生成链路：窗口只申请一次、轮询后按视频 id 取回、ffmpeg 真实拼接。

不联网、不打开紫鸟、不调用 Codex；用假步骤验证编排，用真实 ffmpeg 验证成片。
用法：python verification/video_pipeline_check.py
"""
import asyncio
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.database import Store
from agent_platform.application import build_application
from agent_platform.employees import load_employee_tasks
from agent_platform.employees.erp_video.actions import submit_generation
from agent_platform.employees.video import artifacts, ledger, media, pipeline, repository, resume
from agent_platform.employees.video.steps import (
    s1_evidence, s2_storyboard, s3_frames, s4_submit, s5_clips, s6_package, s7_report)


class Timing:
    def __init__(self, wait=60):
        self.wait = wait

    def read(self):
        return {"video_generation_wait_seconds": self.wait, "erp_upload_timeout_seconds": 180}


class Manager:
    def __init__(self, wait=60):
        self.store = Store(":memory:")
        self.timing_settings = Timing(wait)


class Ctx:
    def __init__(self, task, prior=None):
        self.id = 1
        self.input = {"task": task, "_resume_data": prior or {}}
        self.resumable = True
        self.window_calls = []
        self.logs = []
        self.progress = {}

    def log(self, action, content):
        self.logs.append((action, content))

    def save_progress(self, value):
        self.progress = value

    async def window_for(self, sid):
        self.window_calls.append(sid)
        return {"shop_id": "shop-1"}

    async def step_window(self, sid):
        return await self.window_for(sid)

    async def script(self, argv, **options):
        completed = subprocess.run(argv, capture_output=True, text=True,
                                   timeout=options.get("timeout", 60))
        return {"returncode": completed.returncode, "stdout": completed.stdout,
                "stderr": completed.stderr}

    async def debug_port(self, shop):
        return 9333


TASK = {"sid": "-10900", "asin": "B0TEST", "site": "US", "ratio": "16:9", "requirement_id": "38"}


def check_window_contract(tmp):
    artifacts.BASE = tmp / "window"
    manager = Manager()
    ctx = Ctx(dict(TASK))
    seen = []
    modules = (s1_evidence, s2_storyboard, s3_frames, s4_submit, s5_clips, s6_package, s7_report)

    async def step(_manager, _ctx, task):
        seen.append(task["shop_id"])
        return {"ok": True, "task": {}}

    original = {module: module.run for module in modules}
    original_preflight = pipeline.preflight.check
    for module in modules:
        module.run = step
    pipeline.preflight.check = lambda _manager, _start: None
    try:
        result = asyncio.run(pipeline.generate(manager, ctx))
        assert result["ok"], result
        assert ctx.window_calls == ["-10900"], ctx.window_calls
        assert seen and set(seen) == {"shop-1"}, seen
        assert any(action == "video_generated" for action, _ in ctx.logs), ctx.logs

        async def fail(_manager, _ctx, _task):
            return {"ok": False, "reason": "模拟失败"}

        s4_submit.run = fail
        raised = False
        try:
            asyncio.run(pipeline.generate(manager, Ctx(dict(TASK))))
        except RuntimeError as exc:
            raised = "模拟失败" in str(exc)
        assert raised, "步骤失败必须抛异常，不能把执行记成成功"
    finally:
        for module, run in original.items():
            module.run = run
        pipeline.preflight.check = original_preflight
    manager.store.close()


def check_poll_and_fetch(tmp):
    artifacts.BASE = tmp / "clips"
    manager = Manager()
    ctx = Ctx(dict(TASK))
    calls = []

    async def fake_script(_ctx, _task_id, folder, action, _shop, _conversation, _name,
                          extra=(), timeout=300, debug_port=0):
        calls.append((action, list(extra)))
        if action == "poll":
            polls = sum(1 for name, _ in calls if name == "poll")
            scenes = [{"scene": no, "videoId": f"v{no}"} for no in range(1, 10 if polls > 1 else 9)]
            return {"state": "COMPLETE" if polls > 1 else "IN_PROGRESS", "scenes": scenes}
        if action == "fetch":
            for no in range(1, 10):
                (folder / f"scene{no:02d}.mp4").write_bytes(b"x" * 200)
            return {"state": "DONE"}
        return None

    original = s5_clips._script
    original_sleep = s5_clips.POLL_SECONDS
    s5_clips._script = fake_script
    s5_clips.POLL_SECONDS = 0
    try:
        result = asyncio.run(s5_clips.run(manager, ctx, {"task_id": 42, "conversationId": "c1",
                                                         "shop_id": "shop-1"}))
        assert result["ok"], result
        assert [name for name, _ in calls][:2] == ["poll", "poll"], calls
        fetch = next(extra for name, extra in calls if name == "fetch")
        assert "--scenes" in fetch and "--video-ids" in fetch, fetch
        scenes = fetch[fetch.index("--scenes") + 1]
        videos = fetch[fetch.index("--video-ids") + 1]
        assert scenes == ",".join(str(no) for no in range(1, 10)), scenes
        assert videos.count("=") == 9 and "1=v1" in videos and "9=v9" in videos, videos
    finally:
        s5_clips._script = original
        s5_clips.POLL_SECONDS = original_sleep
    manager.store.close()


def check_package(tmp):
    artifacts.BASE = tmp / "package"
    manager = Manager()
    ctx = Ctx(dict(TASK))
    task_id = 42
    folder = artifacts.task_dir(task_id)
    ffmpeg = media.ffmpeg()
    for no in range(1, 10):
        completed = subprocess.run(
            [ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=black:s=160x90:d=5",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(artifacts.clip_path(task_id, no))],
            capture_output=True, text=True, timeout=60)
        assert completed.returncode == 0, completed.stderr
    result = asyncio.run(s6_package.run(manager, ctx, {"task_id": task_id}))
    assert result["ok"], result
    final = artifacts.final_path(task_id)
    assert final.is_file() and final.stat().st_size > 0
    seconds = asyncio.run(media.duration(ctx, final))
    assert seconds >= 44, seconds
    manager.store.close()


def check_generation_action(tmp):
    store = Store(":memory:")
    manager, _ = build_application(store, None)
    load_employee_tasks(manager)
    row_id = store.insert("erp_video_requirement", {
        "requirement_id": "9001", "asin": "B0TEST", "site": "US", "country": "",
        "video_type": "主图视频", "video_ratio": "16:9", "store_sid": "-10900",
        "store_name": "SDW-US", "fingerprint": "", "status": "PENDING", "reason": "",
        "video_url": "", "storage_key": "", "evidence": "", "reopen_count": 0,
        "pulled_at": 0, "delivered_at": None, "updated_at": 0})
    item_id = submit_generation(manager, row_id)
    item = store.one("SELECT * FROM work_item WHERE id=?", (item_id,))
    assert item and item["business_key"] == "9001", item
    assert item["payload"] == '{"requirement_id": "9001"}', item["payload"]
    assert store.one("SELECT COUNT(*) AS n FROM work_request WHERE task_id IS NOT NULL")["n"] == 0
    assert submit_generation(manager, row_id) == item_id
    assert store.one("SELECT COUNT(*) AS n FROM work_item WHERE business_key='9001'")["n"] == 1
    store.update("erp_video_requirement", row_id, status="DELIVERED")
    raised = False
    try:
        submit_generation(manager, row_id)
    except ValueError as exc:
        raised = "待生成" in str(exc)
    assert raised, "已交付需求不能被重新生成"
    store.close()


def check_report(tmp):
    artifacts.BASE = tmp / "report"
    manager = Manager()
    row_id = manager.store.insert("erp_video_requirement", {
        "requirement_id": "8001", "asin": "B0REPORT", "site": "US", "country": "",
        "video_type": "主图视频", "video_ratio": "16:9", "store_sid": "-10900",
        "store_name": "SDW-US", "fingerprint": "", "status": "PENDING", "reason": "",
        "video_url": "", "storage_key": "", "evidence": "", "reopen_count": 0,
        "pulled_at": 0, "delivered_at": None, "updated_at": 0})
    final = artifacts.final_path(42)
    final.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64)
    ctx = Ctx(dict(TASK))
    original = (s7_report.video_client.build, s7_report.video_client.upload,
                s7_report.video_client.complete)
    s7_report.video_client.build = lambda _manager: object()
    s7_report.video_client.upload = lambda _client, _path, _timeout: ("https://example.test/final.mp4", "key-1")
    s7_report.video_client.complete = lambda _client, _rid, _url, _key: {"applied": True}
    try:
        result = asyncio.run(s7_report.run(manager, ctx, {"task_id": 42, "requirement_id": "8001"}))
        assert result["ok"], result
        saved = manager.store.one("SELECT status,video_url,storage_key FROM erp_video_requirement WHERE id=?", (row_id,))
        assert saved["status"] == "DELIVERED" and saved["video_url"] == "https://example.test/final.mp4", saved
        assert saved["storage_key"] == "key-1", saved
    finally:
        (s7_report.video_client.build, s7_report.video_client.upload,
         s7_report.video_client.complete) = original
    manager.store.close()


def check_resume_assets(tmp):
    artifacts.BASE = tmp / "resume"
    manager = Manager()
    old = {"task_id": "old", "asin": "B0RESUME", "site": "US", "requirement_id": "77"}
    story = {"scenes": [{"scene": no, "start": f"start {no}", "action": f"action {no}",
                         "camera": f"camera {no}", "end": f"end {no}",
                         "preserve": f"preserve {no}", "seconds": 5} for no in range(1, 10)]}
    repository.save_storyboard(manager.store, old, story)
    for no in range(1, 10):
        path = artifacts.frame_path("old", no)
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([no]) * 64)
        repository.save_frame(manager.store, old, no, path, artifacts.digest(path))
    new = {"task_id": "new", "asin": "B0RESUME", "site": "US"}
    assert resume.load(manager, new), "同 ASIN 已落库的九镜应能复用"
    assert artifacts.absolute("new", new["storyboard"]).is_file()
    assert len(ledger.missing(manager.store, "new", ledger.FRAME, 9)) == 0
    manager.store.close()


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    artifacts.BASE = ROOT / "data" / "video"
    with tempfile.TemporaryDirectory(prefix="video-check-") as name:
        tmp = Path(name)
        check_window_contract(tmp)
        check_poll_and_fetch(tmp)
        check_package(tmp)
        check_resume_assets(tmp)
        check_report(tmp)
    check_generation_action(None)
    print("摄影生成链路校验通过：窗口只申请一次、轮询后取回、ffmpeg 拼接与时长核验、落库续做、回传状态、按需求提交生成")


if __name__ == "__main__":
    main()
