"""s6 成片：九段按镜号拼接，核验每段与成片的真实时长。

输入：scene01–scene09.mp4
输出：final.mp4
依赖：ffmpeg/ffprobe（deploy/install-ffmpeg.ps1 或 FFMPEG_PATH）
"""
from .. import artifacts, media, rules


async def _concat(ctx, binary, listing, final, copy):
    args = [binary, "-y", "-f", "concat", "-safe", "0", "-i", str(listing)]
    if copy:
        args += ["-c", "copy"]
    else:
        args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart"]
    args.append(str(final))
    return await ctx.script(args, timeout=1800)


async def run(manager, ctx, task):
    todo = [no for no in range(1, rules.SCENES + 1)
            if not artifacts.clip_path(task["task_id"], no).is_file()]
    if todo:
        return {"ok": False, "reason": f"缺第 {todo} 镜片段，不能拼接"}
    binary = media.ffmpeg()
    listing = artifacts.task_dir(task["task_id"]) / "concat.txt"
    listing.write_text("\n".join(
        f"file '{artifacts.clip_path(task['task_id'], no).as_posix()}'"
        for no in range(1, rules.SCENES + 1)), encoding="utf-8")
    final = artifacts.final_path(task["task_id"])
    result = await _concat(ctx, binary, listing, final, copy=True)
    if result.get("returncode") != 0 or not final.is_file() or final.stat().st_size == 0:
        # 九段参数不完全一致时流复制会失败；再按统一编码拼一次，仍失败就保留原始原因。
        result = await _concat(ctx, binary, listing, final, copy=False)
    if result.get("returncode") != 0 or not final.is_file() or final.stat().st_size == 0:
        return {"ok": False, "reason": f"拼接失败：{result.get('stderr') or result.get('returncode')}"}

    total = 0.0
    for no in range(1, rules.SCENES + 1):
        seconds = await media.duration(ctx, artifacts.clip_path(task["task_id"], no))
        if seconds < rules.MIN_SCENE_SECONDS - 0.5:
            return {"ok": False, "reason": f"第 {no} 镜只有 {seconds:.1f} 秒，不足 {rules.MIN_SCENE_SECONDS} 秒"}
        total += seconds
    final_seconds = await media.duration(ctx, final)
    if final_seconds + 1 < total:
        return {"ok": False, "reason": f"成片 {final_seconds:.1f} 秒比九段合计 {total:.1f} 秒短，拼接不完整"}
    if final_seconds < rules.MIN_TOTAL_SECONDS:
        return {"ok": False, "reason": f"成片只有 {final_seconds:.1f} 秒，不足 {rules.MIN_TOTAL_SECONDS} 秒"}
    return {"ok": True, "task": {"final": artifacts.relative(task["task_id"], final)}}
