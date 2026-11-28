"""s4 提交 Creative Studio：上传九张首帧并提交生成。

输入：九张首帧 + storyboard.json
输出：conversationId + 提交回执
依赖：scripts/video-platform-direct.py（通过浏览器调试端口执行页面脚本）
"""
import json
import sys
from pathlib import Path

from .....framework.results import Transient
from .. import artifacts, ledger, rules

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
DIRECT = SCRIPTS / "video-platform-direct.py"


def round_token(task):
    return f"{task['task_id']}-round1"


def _seconds(scene):
    value = scene.get("seconds")
    return value if isinstance(value, int) and value > 0 else rules.MIN_SCENE_SECONDS


def _number(value):
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def round1(story, task):
    scenes = sorted(story["scenes"], key=lambda item: int(item["scene"]))
    total = sum(_seconds(scene) for scene in scenes)
    ratio = str(task.get("ratio") or rules.DEFAULT_RATIO)
    text = (f"Product: {task['asin']} | ad | {ratio} | target {_number(total)} seconds | 9 scenes.\n"
            "Use the nine attached first frames in the exact S01–S09 mapping below. "
            "Animate one scene from each corresponding image and assemble in order. "
            "Use the actual supplied images as the starting states; preserve the established "
            "product and character identities. Scene durations are editing targets; if "
            "unsupported, report the available durations before changing the plan. "
            "This round creates moving footage without added captions, branding overlays, "
            "CTA, narration or music. Show the assembled preview after generation.")
    for no, scene in enumerate(scenes, start=1):
        text += (f"\n\nS0{no} | attachment {no}: scene0{no}.png | approximately "
                 f"{_number(_seconds(scene))} seconds.\n")
        text += f"Scene and start: {scene['start']}\n"
        text += f"Action: {scene['action']}\n"
        text += f"Camera: {str(scene['camera']).rstrip('.')}\n"
        text += f"End state: {scene['end']}\n"
        text += f"Preserve: {scene.get('preserve') or 'the exact product structure, colour and quantity shown in the attached frame.'}"
    text += f"\n\nRound token: {round_token(task)}"
    return text


def _binding(folder):
    path = folder / "api-start" / "binding.json"
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


async def run(ctx, task):
    if not DIRECT.is_file():
        return {"ok": False, "reason": "会话脚本未迁入：employees/erp_video/video/scripts/video-platform-direct.py"}
    store = ctx.services.store
    folder = artifacts.task_dir(task["task_id"])
    ledger.ensure(store)
    known = _binding(folder)
    conversation = str(task.get("conversationId") or known.get("conversationId") or "")
    if conversation:
        # 上次提交已经拿到会话：会话号就是提交结果，直接落确认点，不再上传九张首帧，也不开第二个会话。
        task = {**task, "conversationId": conversation,
                "projectId": str(task.get("projectId") or known.get("projectId") or "")}
        ctx.save_progress({**ctx.progress, "task": task})
        if not ctx.submitted:
            ctx.mark_submitted()
        ctx.mark_confirmed()
        return {"ok": True, "task": {"conversationId": conversation,
                                     "projectId": task["projectId"]}}
    todo = ledger.missing(store, task["task_id"], ledger.FRAME, rules.SCENES)
    if todo:
        return {"ok": False, "reason": f"首帧未齐：缺第 {todo} 镜"}
    shop = str(ctx.shop_id or "")
    if not shop:
        return {"ok": False, "reason": "执行没有拿到窗口，不能提交 Creative Studio"}
    debug_port = await ctx.debug_port()
    story = json.loads(artifacts.absolute(task["task_id"], task["storyboard"]).read_text(encoding="utf-8"))
    frames = [{"scene": f"scene{no:02d}",
               "path": str(artifacts.frame_path(task["task_id"], no)),
               "sha256": artifacts.digest(artifacts.frame_path(task["task_id"], no)),
               "frameStatus": "PASS"} for no in range(1, rules.SCENES + 1)]
    frames_file = folder / "frames.json"
    frames_file.write_text(json.dumps(frames, ensure_ascii=False, indent=2), encoding="utf-8")
    message_file = folder / "message.txt"
    message_file.write_text(round1(story, task), encoding="utf-8")
    result_file = folder / "direct-submit.json"
    await ctx.script([sys.executable, str(DIRECT), "--action", "submit",
                      "--task-id", str(task["task_id"]), "--store-id", shop,
                      "--debug-port", str(debug_port), "--api-start", str(folder / "api-start"),
                      "--assets", str(folder), "--frames", str(frames_file),
                      "--message", str(message_file), "--operation-id", "round1",
                      "--skill", str(SCRIPTS), "--result", str(result_file)], timeout=1800)
    if not result_file.is_file():
        return {"ok": False, "reason": "提交没有回执，按结果未知处理"}
    receipt = json.loads(result_file.read_text(encoding="utf-8"))
    state = str(receipt.get("state") or "")
    if state == "RETRY":
        raise Transient(f"提交等待窗口恢复：{receipt.get('reason') or ''}")
    conversation = str(receipt.get("conversationId") or "")
    if not conversation:
        detail = str(receipt.get("reason") or state or "结果未知")[:400]
        return {"ok": False, "reason": f"提交未取得会话：{detail}"}
    task = {**task, "conversationId": conversation,
            "projectId": str(receipt.get("projectId") or "")}
    # 会话号已拿到：按框架语义记为已提交且已确认，s5 负责继续等视频。
    ctx.save_progress({**ctx.progress, "task": task})
    if not ctx.submitted:
        ctx.mark_submitted()
    ctx.mark_confirmed()
    return {"ok": True, "task": {"conversationId": conversation,
                                 "projectId": task["projectId"]}}
