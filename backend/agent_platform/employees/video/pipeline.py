"""鐢熸垚娴佺▼锛氱敵璇蜂竴娆＄獥鍙ｏ紝鎸夐『搴忚皟鐢ㄦ楠わ紝鍐欐鏌ョ偣锛屽け璐ュ嵆鍋溿€?
鍚屼竴 ASIN+搴楅摵+瑙嗛绫诲瀷浣跨敤鍚屼竴涓ǔ瀹氬伐浣滅洰褰曪紱鎵ц閲嶅惎鎴栬嚜鍔ㄩ噸璇曚笉浼氫涪鎺夊凡鍑虹殑棣栧抚銆?绐楀彛鍙湪杩欓噷鐢宠涓€娆★紝鍚庣画姝ラ澶嶇敤鍚屼竴涓?shop_id锛涗笟鍔℃楠や笉瑙ｆ瀽 sid銆佷笉鑷繁寮€绐椼€?"""
from . import artifacts, ledger, preflight
from .steps import s1_evidence, s2_storyboard, s3_frames, s4_submit, s5_clips, s6_package, s7_report

STEPS = (
    ("EVIDENCE", s1_evidence),
    ("STORYBOARD", s2_storyboard),
    ("FRAMES", s3_frames),
    ("SUBMITTED", s4_submit),
    ("CLIPS", s5_clips),
    ("PACKAGED", s6_package),
    ("REPORTED", s7_report),
)
STAGES = tuple(stage for stage, _ in STEPS)


def _save(ctx, stage, task):
    if getattr(ctx, "resumable", False):
        ctx.save_progress({"stage": stage, "task": task})


async def generate(manager, ctx):
    task = dict(ctx.input.get("task") or {})
    prior = ctx.input.get("_resume_data")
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
            raise ValueError(f"鐢熸垚浠诲姟闇€瑕?{key}")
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
    if start < 3:
        # 閲嶈瘯/閲嶅惎鏃跺伐浣滅洰褰曢噷宸叉湁涔濋暅鑴氭湰锛氱洿鎺ヨˉ棣栧抚锛屼笉鍐嶉噸澶嶈鍟嗗搧椤靛拰鍐欏垎闀溿€?        if (artifacts.task_dir(task["task_id"]) / "storyboard.json").is_file():
            if storyboard.is_file():
                task["storyboard"] = "storyboard.json"
                skip = 2

    try:
        preflight.check(manager, skip)
    except Exception as exc:  # noqa: BLE001
        ctx.log("video_failed", {"stage": "PREFLIGHT", "reason": str(exc)})
        raise

    if skip < 5:
        lease = await ctx.step_window(task["sid"])
        task["shop_id"] = lease["shop_id"]

    for index, (name, module) in enumerate(STEPS):
        if index < skip:
            continue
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
            reason = result.get("reason") or "\u672a\u63d0\u4f9b\u539f\u56e0"
            ctx.log("video_failed", {"stage": name, "reason": reason})
            error = RuntimeError(name + " \u5931\u8d25\uff1a" + reason)
            error.stage = name
            error.result = result
            raise error
        task.update(result.get("task") or {})
        next_stage = STEPS[index + 1][0] if index + 1 < len(STEPS) else "DONE"
        _save(ctx, next_stage, task)

    ctx.log("video_generated", {"asin": task.get("asin"), "video": task.get("videoUrl", "")})
    return {"ok": True, "video": task.get("videoUrl", "")}


def register(manager):
    async def handler(ctx):
        return await generate(manager, ctx)

    manager.register("video.generate", handler, restart_safe=True)

