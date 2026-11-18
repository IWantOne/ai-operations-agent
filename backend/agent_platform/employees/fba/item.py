"""FBA 单条明细：提交（受 allow_submit 控制）→ 只读回查；结果只返回三态。"""
import json


async def process_items(ctx):
    if ctx.input.get("allow_submit") is True:
        submitted = await ctx.run_step("fba.submit", {
            "allow_submit": True,
            "sid": str(ctx.input.get("sid") or ""),
            "limit": int(ctx.input.get("limit", 1)),
            "max_pages": int(ctx.input.get("max_pages", 40)),
            "language": str(ctx.input.get("language", "zh_CN")),
        })
    else:
        submitted = {"skipped": "allow_submit=false"}
    readback = await ctx.run_step("fba.readback", {
        "limit": int(ctx.input.get("readback_limit", 200)),
        "max_groups": int(ctx.input.get("max_groups", 5)),
        "max_pages": int(ctx.input.get("max_pages", 40)),
    })
    return {"submitted": submitted, "readback": readback}


def register(manager):
    async def item(ctx):
        payload = ctx.input.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError):
                payload = {}
        target = str((payload or {}).get("sid") or ctx.input.get("sid") or "")
        if not target:
            return {"result": "FAILED", "reason": "条目缺少店铺 sid", "evidence": {}}
        original = ctx.input
        ctx.input = {**original, "sid": target, "allow_submit": True}
        try:
            result = await process_items(ctx)
        finally:
            ctx.input = original
        return {"result": "SUCCEEDED", "reason": str(result or "")[:200], "evidence": {}}

    manager.register("fba.item", item)
