"""FBA 条目处理：只跑单条条目的提交（受 allow_submit 控制）→ 只读回查。"""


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
