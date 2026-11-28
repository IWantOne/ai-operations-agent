"""s5 逐镜状态与九段下载：先轮询到齐，再按平台视频 id 逐段取回。

输入：conversationId + 执行借到的窗口
输出：scene01–scene09.mp4 + 台账
依赖：scripts/video-platform-direct.py（poll / resume / fetch）

等待上限来自时间配置 `video_generation_wait_seconds`；这里只负责按固定节拍读状态。
平台停在提问或 422 时立即停下并保留原文，不猜、不重发。
"""
import asyncio
import json
import sys

from .....framework.results import Transient
from .. import artifacts, ledger, rules
from .s4_submit import DIRECT, SCRIPTS

POLL_SECONDS = 45


async def _script(ctx, task_id, folder, action, shop, conversation, result_name, extra=(), timeout=300, debug_port=0):
    result_file = folder / result_name
    result_file.unlink(missing_ok=True)
    argv = [sys.executable, str(DIRECT), "--action", action,
            "--task-id", str(task_id), "--store-id", shop,
            "--debug-port", str(debug_port), "--api-start", str(folder / "api-start"),
            "--assets", str(folder), "--conversation-id", conversation,
            "--skill", str(SCRIPTS), "--result", str(result_file), *extra]
    await ctx.script(argv, timeout=timeout)
    if not result_file.is_file():
        return None
    try:
        receipt = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return receipt if isinstance(receipt, dict) else None


def _videos(receipt):
    found = {}
    for item in receipt.get("scenes") or []:
        if not isinstance(item, dict):
            continue
        no = item.get("scene")
        video = str(item.get("videoId") or "")
        if isinstance(no, int) and 1 <= no <= rules.SCENES and video:
            found[no] = video
    return found


def _questions(receipt):
    texts = []
    for item in receipt.get("questions") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if text:
            texts.append(text[:300])
    return " / ".join(texts[:3])


def _failures(receipt):
    texts = []
    for item in receipt.get("failures") or []:
        if not isinstance(item, dict):
            continue
        scene = item.get("scene")
        reason = str(item.get("reason") or item.get("code") or "").strip()
        if reason:
            texts.append(f"S{scene}: {reason}")
    return " / ".join(texts[:3])


async def _nudge(ctx, task_id, folder, shop, conversation, missing, debug_port):
    key = "-".join(str(no) for no in missing)
    message = folder / f"continue-{key}.txt"
    message.write_text(
        "Continue this project. Animate the remaining scenes from their existing first frames: "
        + ", ".join(f"S0{no}" for no in missing)
        + ". Do not add captions, branding, narration or music in this round. "
        "Show the assembled preview after generation.",
        encoding="utf-8")
    return await _script(ctx, task_id, folder, "resume", shop, conversation,
                         f"direct-resume-{key}.json",
                         ["--message", str(message), "--operation-id", f"continue-{key}"],
                         timeout=900, debug_port=debug_port)


async def run(ctx, task):
    store = ctx.services.store
    conversation = str(task.get("conversationId") or "")
    if not conversation:
        return {"ok": False, "reason": "缺少 conversationId"}
    shop = str(ctx.shop_id or "")
    if not shop:
        return {"ok": False, "reason": "执行没有拿到窗口，不能读取生成进度"}
    debug_port = await ctx.debug_port()
    folder = artifacts.task_dir(task["task_id"])
    ledger.ensure(store)
    timing = ctx.services.timing.read()
    wait = timing["video_generation_wait_seconds"]
    reserve = timing["detail_timeout_reserve_seconds"]
    loop = asyncio.get_running_loop()
    end = loop.time() + wait
    if ctx.deadline is not None:
        # 长等待按明细截止点切段：到点前回队尾，下一轮沿用同一个 conversationId。
        end = min(end, ctx.deadline - reserve)
    if end <= loop.time():
        raise Transient("等待生成超时：本轮剩余时间不足，回队尾继续")
    nudged = set()
    receipt = {}
    state = ""

    while True:
        timeout = max(60, min(600, int(end - loop.time()) + 30))
        try:
            receipt = await _script(ctx, task["task_id"], folder, "poll", shop, conversation,
                                    "direct-poll.json", debug_port=debug_port, timeout=timeout)
        except TimeoutError as exc:
            raise Transient(f"轮询脚本超时：{exc}") from exc
        if receipt is None:
            return {"ok": False, "reason": "轮询没有回执，不能确认平台状态"}
        state = str(receipt.get("state") or "")
        videos = _videos(receipt)
        missing = [no for no in range(1, rules.SCENES + 1) if no not in videos]
        if not missing:
            break
        if state == "REPAIR_REQUIRED":
            return {"ok": False, "reason": "平台要求定向修复：" + (_failures(receipt) or "未说明哪一镜")}
        if state == "AWAITING_ANSWER":
            return {"ok": False, "reason": "平台停下来提问，需人工答复后才继续：" + (_questions(receipt) or "未提供问题原文")}
        if state in {"NO_CONVERSATION", "FAILED"}:
            detail = str(receipt.get("reason") or receipt.get("error") or "")
            return {"ok": False, "reason": f"平台状态无法确认：{state} {detail}".strip()}
        if state == "COMPLETE" and missing:
            return {"ok": False, "reason": f"平台标记完成但缺第 {missing} 镜，需核对工程快照"}
        if state not in {"IN_PROGRESS", "NOT_READY", "NEEDS_CONTINUATION", "COMPLETE"}:
            return {"ok": False, "reason": f"平台返回未知状态：{state}"}
        if state == "NEEDS_CONTINUATION" and tuple(missing) not in nudged:
            nudged.add(tuple(missing))
            await _nudge(ctx, task["task_id"], folder, shop, conversation, missing, debug_port)
        if loop.time() >= end:
            raise Transient(f"等待生成超时：{state or '未就绪'}，仍缺第 {missing} 镜")
        await asyncio.sleep(POLL_SECONDS)

    local = ledger.missing(store, task["task_id"], ledger.CLIP, rules.SCENES)
    if not local:
        return {"ok": True, "task": {}}
    videos_arg = ",".join(f"{no}={videos[no]}" for no in local if videos.get(no))
    fetch = await _script(ctx, task["task_id"], folder, "fetch", shop, conversation, "direct-fetch.json",
                          ["--scenes", ",".join(str(no) for no in local),
                           "--video-ids", videos_arg],
                          timeout=wait + 300, debug_port=debug_port)
    if fetch is None:
        return {"ok": False, "reason": "取回没有回执，按缺镜处理"}
    for no in range(1, rules.SCENES + 1):
        path = artifacts.clip_path(task["task_id"], no)
        if path.is_file() and path.stat().st_size > 0:
            ledger.settle(store, task["task_id"], no, ledger.CLIP, "DONE",
                          artifacts.relative(task["task_id"], path), artifacts.digest(path))
    todo = ledger.missing(store, task["task_id"], ledger.CLIP, rules.SCENES)
    if todo:
        failed = fetch.get("failed") or {}
        detail = "；".join(f"S{no}: {failed.get(str(no), fetch.get('reason', ''))}" for no in todo[:3])
        return {"ok": False, "reason": f"九段未齐：缺第 {todo} 镜（{detail or fetch.get('state', '')}）"}
    return {"ok": True, "task": {}}
