"""s3 九张首帧：逐镜生成，只认真实落盘的图片，不合格就定向重试。

输入：storyboard.json + facts.json
输出：sceneNN.png + 台账（sha256、状态）
依赖：codex（内置图像生成）

不接受脚本画图、纯色占位、拼图或与其他镜重复的图片；每镜最多修两次。
"""
import json
import struct

from .. import artifacts, ledger, repository, rules

MIN_FRAME_BYTES = 30_000
MIN_WIDTH, MIN_HEIGHT = 512, 288

PROMPT = """为商品视频生成第 {scene} 镜的首帧图片。

商品：{facts}
全片方向：{direction}
画面比例：{ratio}
本镜：
- 起始：{start}
- 动作：{action}
- 机位：{camera}
- 结束：{end}
- 保持：{preserve}
- 模特要求：{model_rule}

要求：
1. 必须使用你的内置图像生成能力生成照片级画面；不要用 Python、PIL、SVG、canvas 写代码画图，也不要直接复制商品原图。
2. 单张独立图片，不要拼图、不要重复其他镜头；商品结构、颜色、数量、尺度真实。
3. 输出为 PNG，至少 512×288。
4. 把 PNG 保存到：{path}
保存成功后只输出：DONE"""


def _inspect(path):
    """返回 (尺寸, 问题)；问题为空才算合格。"""
    try:
        data = path.read_bytes()
    except OSError:
        return None, "没有落盘"
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None, "不是 PNG"
    if len(data) < MIN_FRAME_BYTES:
        return None, f"文件只有 {len(data)} 字节，像占位图而不是生成图"
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None, "PNG 头不完整"
    width, height = struct.unpack(">II", data[16:24])
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        return None, f"尺寸 {width}×{height} 小于 {MIN_WIDTH}×{MIN_HEIGHT}"
    return (width, height), ""


def _restore(manager, task):
    """legacy：不再从其他任务恢复首帧；同一稳定工作目录由台账续做。"""
    return 0


async def run(manager, ctx, task):
    story = json.loads(artifacts.absolute(task["task_id"], task["storyboard"]).read_text(encoding="utf-8"))
    facts_path = task.get("facts")
    facts = {}
    if facts_path and artifacts.absolute(task["task_id"], facts_path).is_file():
        facts = json.loads(artifacts.absolute(task["task_id"], facts_path).read_text(encoding="utf-8"))
    todo = ledger.missing(manager.store, task["task_id"], ledger.FRAME, rules.SCENES)
    completed = rules.SCENES - len(todo)
    for scene_no in todo:
        scene = next((item for item in story["scenes"] if int(item.get("scene", 0)) == scene_no), None)
        if scene is None:
            return {"ok": False, "reason": f"九镜里没有第 {scene_no} 镜"}
        path = artifacts.frame_path(task["task_id"], scene_no)
        model_rule = (
            "必须出现适龄真人模特穿着或使用商品（至少半身入镜，脸/身体自然）；"
            "儿童款：适龄儿童、干燥、不下水的日常场景（室内或池边），不拍下水/湿身；"
            "不能是平铺、衣架、人台、只露手或商品单独特写。"
            if scene.get("model") is True else
            "商品平铺/静物特写，不要出现人物、手或人体模特。")
        problem = ""
        for attempt in range(rules.MAX_FRAME_REPAIRS + 1):
            path.unlink(missing_ok=True)
            prompt = PROMPT.format(
                scene=scene_no, facts=json.dumps(facts, ensure_ascii=False),
                direction=story.get("direction", ""), ratio=task.get("ratio") or rules.DEFAULT_RATIO,
                start=scene.get("start", ""), action=scene.get("action", ""),
                camera=scene.get("camera", ""), end=scene.get("end", ""),
                preserve=scene.get("preserve", ""), model_rule=model_rule, path=str(path))
            if problem:
                prompt += f"\n\n上一次没有通过：{problem}。请重新生成，不要复用上一次的文件。"
            await ctx.tool("codex", prompt=prompt)
            _, problem = _inspect(path)
            if not problem:
                digest = artifacts.digest(path)
                used = {row["frame_sha256"] for no, row in ledger.rows(manager.store, task["task_id"]).items()
                        if no != scene_no and row["frame_state"] == "DONE"}
                if digest in used:
                    problem = "与其他镜头的主图重复"
            if problem:
                ledger.fail(manager.store, task["task_id"], scene_no, ledger.FRAME, problem)
                continue
            digest = artifacts.digest(path)
            ledger.settle(manager.store, task["task_id"], scene_no, ledger.FRAME, "DONE",
                          artifacts.relative(task["task_id"], path), digest)
            repository.save_frame(manager.store, task, scene_no, path, digest)
            completed += 1
            ctx.log("video_frame", {"stage": "FRAMES", "scene": scene_no,
                                    "done": completed, "total": rules.SCENES})
            break
        else:
            return {"ok": False, "reason": f"第 {scene_no} 镜首帧不合格：{problem}"}
    return {"ok": True, "task": {}, "frames": len(todo)}
