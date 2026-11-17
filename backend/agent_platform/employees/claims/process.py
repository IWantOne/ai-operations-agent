"""索赔条目处理：只跑单条条目的核验 → 提交 → 回填。"""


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
