"""生成流程：按步骤顺序执行，窗口按步骤借还，写检查点，失败即停。

同一 ASIN+店铺+视频类型共用一个稳定工作目录；执行重启或重试不丢已出的首帧。
窗口是步骤的资源：只有需要页面的步骤才借，连续窗口步骤复用同一个租约，
中间不需要窗口的步骤先把窗口还掉。业务步骤不解析 sid、不自己开窗。
"""
from . import artifacts, ledger, preflight
from .steps import s1_evidence, s2_storyboard, s3_frames, s4_submit, s5_clips, s6_package, s7_report

STEPS = (
    ("EVIDENCE", s1_evidence, True),
    ("STORYBOARD", s2_storyboard, False),
    ("FRAMES", s3_frames, False),
    ("SUBMITTED", s4_submit, True),
    ("CLIPS", s5_clips, True),
    ("PACKAGED", s6_package, False),
    ("REPORTED", s7_report, False),
)
STAGES = tuple(stage for stage, _, _ in STEPS)


def _save(ctx, stage, task):
    if getattr(ctx, "resumable", False):
        ctx.save_progress({"stage": stage, "task": task})


async def generate(manager, ctx):
    task = dict(ctx.input.get("task") or {})
    prior = ctx.progress if getattr(ctx, "resumable", False) else {}
    prior = prior if isinstance(prior, dict) else {}
    previous = prior.get("task")
    previous = previous if isinstance(previous, dict) else {}
    task.update(previous)
    task.pop("shop_id", None)
    task["task_id"] = previous.get("task_id") or artifacts.work_id(
        task.get("sid"), task.get("asin"), task.get("site"), task.get("video_type"))
    task["execution_id"] = ctx.id
    for key in ("sid", "asin", "requirement_id"):
        if not task.get(key):
            raise ValueError(f"生成任务需要 {key}")
    task.setdefault("site", "US")

    stage = prior.get("stage")
    start = STAGES.index(stage) if stage in STAGES else 0
    if start >= len(STEPS):
        return {"ok": True, "video": task.get("videoUrl", "")}

    ledger.ensure(manager.store)
    storyboard = artifacts.task_dir(task["task_id"]) / "storyboard.json"
    skip = start
    if skip >= 2 and not storyboard.is_file():
        # 断点指向的九镜脚本已不在工作目录：从商品页证据重新生成，不在缺文件的步骤上硬跑。
        task.pop("storyboard", None)
        skip = 0
    if skip < 2 and storyboard.is_file():
        # 工作目录里已有九镜脚本：直接补首帧，不再重复读商品页和写分镜。
        task["storyboard"] = "storyboard.json"
        skip = 2

    try:
        preflight.check(manager, skip)
    except Exception as exc:  # noqa: BLE001
        ctx.log("video_failed", {"stage": "PREFLIGHT", "reason": str(exc)})
        raise

    lease = None
    try:
        for index, (name, module, needs_window) in enumerate(STEPS):
            if index < skip:
                continue
            if needs_window and lease is None:
                lease = await ctx.window_for(task["sid"])
                task["shop_id"] = lease["shop_id"]
            elif not needs_window and lease is not None:
                await ctx.release(lease["id"])
                lease = None
            _save(ctx, name, task)
            try:
                result = await module.run(manager, ctx, task)
            except Exception as exc:  # noqa: BLE001
                ctx.log("video_failed", {"stage": name, "reason": f"{type(exc).__name__}: {exc}"})
                exc.stage = name
                raise
            ctx.log("video_step", {"stage": name, "ok": result.get("ok"),
                                   "reason": result.get("reason", "")})
            if not result.get("ok"):
                reason = result.get("reason") or "未提供原因"
                ctx.log("video_failed", {"stage": name, "reason": reason})
                error = RuntimeError(name + " 失败：" + reason)
                error.stage = name
                error.result = result
                raise error
            task.update(result.get("task") or {})
            next_stage = STEPS[index + 1][0] if index + 1 < len(STEPS) else "DONE"
            _save(ctx, next_stage, task)
    finally:
        if lease is not None:
            try:
                await ctx.release(lease["id"])
            except Exception:
                pass

    ctx.log("video_generated", {"asin": task.get("asin"), "video": task.get("videoUrl", "")})
    return {"ok": True, "video": task.get("videoUrl", "")}


def register(manager):
    async def handler(ctx):
        return await generate(manager, ctx)

    manager.register("video.generate", handler, restart_safe=True)
