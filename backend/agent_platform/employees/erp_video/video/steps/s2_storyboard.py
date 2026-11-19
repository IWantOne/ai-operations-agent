"""s2 九镜脚本：先写全片简报与摄影方向，再排九镜。

输入：facts.json
输出：storyboard.json（九镜，每镜 Scene/Start/Action/Camera/End/Preserve/seconds）
依赖：codex 工具
"""
import json

from .. import artifacts, repository, rules

PROMPT = """你是商品视频分镜师。只输出一个 JSON，不要解释、不要 Markdown。

商品事实：{facts}

要求：
1. 先写全片简报 concept 和摄影方向 direction；
2. 输出 scenes 数组，正好 9 个，scene 从 1 到 9；
3. 每镜字段：scene(数字)、start、action、camera、end、preserve、seconds(整数，至少 5)、model(布尔)、tiled(布尔)；
4. **最多 3 镜可以是商品平铺/静物**（tiled=true、model=false）；**其余至少 6 镜必须是真人模特穿着或使用商品**（model=true、tiled=false），放在真实使用场景里，不能是衣架、人台或只露一只手；
   儿童款写明：适龄儿童、干燥、不下水的日常场景（室内或池边），不拍下水/湿身；
5. 每镜一个职责，不套固定槽位；平铺镜不超过 3 镜；
6. 语言跟随站点 {site}。
格式：{{"concept":"...","direction":"...","scenes":[{{"scene":1,"start":"...","action":"...","camera":"...","end":"...","preserve":"...","seconds":5,"model":true,"tiled":false}}]}}"""


async def run(ctx, task):
    facts = json.loads(artifacts.absolute(task["task_id"], task["facts"]).read_text(encoding="utf-8"))
    prompt = PROMPT.format(facts=json.dumps(facts, ensure_ascii=False), site=facts.get("site"))
    result = await ctx.tool("codex", readonly=False, prompt=prompt)
    text = str(result.get("stdout") or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {"ok": False, "reason": "codex 没有返回 JSON"}
    try:
        story = json.loads(text[start:end + 1])
    except ValueError as exc:
        return {"ok": False, "reason": f"九镜 JSON 解析失败：{exc}"}
    scenes = story.get("scenes") or []
    if len(scenes) != rules.SCENES:
        return {"ok": False, "reason": f"九镜镜数不对：{len(scenes)}"}
    if not all(rules.valid_scene(scene) for scene in scenes):
        return {"ok": False, "reason": "九镜不合格：缺项、时长不足或 model 标记缺失"}
    models = rules.model_count(scenes)
    if models < rules.MIN_MODEL_SCENES:
        return {"ok": False, "reason": f"模特镜不足：{models}/9，至少 {rules.MIN_MODEL_SCENES} 镜（平铺最多 3 镜）"}
    if rules.tiled_count(scenes) > rules.MAX_TILED_SCENES:
        return {"ok": False, "reason": f"平铺镜超过 {rules.MAX_TILED_SCENES} 镜"}
    if not rules.valid_storyboard(scenes):
        return {"ok": False, "reason": "九镜不合格：镜号、总时长或模特镜平铺标记不合规"}
    target = artifacts.task_dir(task["task_id"]) / "storyboard.json"
    target.write_text(json.dumps(story, ensure_ascii=False, indent=2), encoding="utf-8")
    repository.save_storyboard(ctx.services.store, task, story)
    return {"ok": True, "task": {"storyboard": str(target)}, "scenes": len(scenes), "models": models}
