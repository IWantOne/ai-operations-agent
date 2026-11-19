"""生成流程：按步骤顺序执行，窗口按步骤借还，写检查点，失败即停。

同一 ASIN+店铺+视频类型共用一个稳定工作目录；执行重启或重试不丢已出的首帧。
窗口是步骤的资源：只有需要页面的步骤才借，连续窗口步骤共用一个 ctx.window() 块，
中间不需要窗口的步骤不占窗口。进度只认 ctx.progress，不按文件存在与否跳过步骤。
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


async def _advance(ctx, task, index):
    name, module, _ = STEPS[index]
    try:
        result = await module.run(ctx, task)
    except Exception as exc:  # noqa: BLE001  # 记阶段后原样抛出，由 run/runner 结算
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
    ctx.save_progress({"stage": next_stage, "task": task})
    return index + 1


async def generate(ctx, task):
    task = dict(task)
    prior = ctx.progress
    previous = prior.get("task")
    previous = previous if isinstance(previous, dict) else {}
    task.update(previous)
    task.pop("shop_id", None)
    task["task_id"] = previous.get("task_id") or artifacts.work_id(
        task.get("sid"), task.get("asin"), task.get("site"), task.get("video_type"))
    for key in ("sid", "asin", "requirement_id"):
        if not task.get(key):
            raise ValueError(f"生成任务需要 {key}")
    task.setdefault("site", "US")

    stage = prior.get("stage")
    start = STAGES.index(stage) if stage in STAGES else 0

    ledger.ensure(ctx.services.store)
    problems = preflight.check(start)
    if problems:
        reason = "缺少依赖：" + "；".join(problems)
        ctx.log("video_failed", {"stage": "PREFLIGHT", "reason": reason})
        raise preflight.MissingDependency(reason)

    index = start
    while index < len(STEPS):
        _, _, needs_window = STEPS[index]
        if needs_window:
            # 连续的窗口步骤（s4 提交 + s5 收视频）共用一次借还；s1 单独一块。
            async with ctx.window():
                while index < len(STEPS) and STEPS[index][2]:
                    index = await _advance(ctx, task, index)
        else:
            index = await _advance(ctx, task, index)

    ctx.log("video_generated", {"asin": task.get("asin"), "video": task.get("videoUrl", "")})
    return {"ok": True, "video": task.get("videoUrl", "")}
