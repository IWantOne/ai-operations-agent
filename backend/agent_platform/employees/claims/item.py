"""索赔单条明细：核验 → 提交 → 回填；结果只返回三态。"""
import json


async def process_items(ctx):
    limit = int(ctx.input.get("limit", 3))
    target = ctx.input.get("claim_id")
    values = {"limit": limit}
    if target is not None:
        values["claim_id"] = target
    checked = await ctx.run_step("claims.check", values)
    submitted = await ctx.run_step("claims.submit", values)
    reported = await ctx.run_step("claims.report", {})
    return {"checked": checked, "submitted": submitted, "reported": reported}


def register(manager):
    async def item(ctx):
        payload = ctx.input.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError):
                payload = {}
        target = str(ctx.input.get("business_key") or (payload or {}).get("claim_id") or "")
        if not target:
            return {"result": "FAILED", "reason": "条目缺少 business_key", "evidence": {}}
        original = ctx.input
        ctx.input = {**original, "claim_id": target}
        try:
            result = await process_items(ctx)
        finally:
            ctx.input = original
        return {"result": "SUCCEEDED", "reason": str(result or "")[:200], "evidence": {}}

    manager.register("claims.item", item)
