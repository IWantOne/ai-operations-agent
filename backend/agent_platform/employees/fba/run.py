"""FBA 明细：一次借窗完成成本核查、提交与回读。"""
from ...framework.results import Failed, NeedsReview, Succeeded
from . import audit, readback, submit


def _client(ctx):
    """智易飞客户端只从 ctx.services（只读连接配置）构造，不在员工里读配置。"""
    from ...tools.effiseller import client_for
    return client_for(ctx.services)


async def run(item, ctx):
    kind = (item.payload or {}).get("kind")
    if kind != "audit":
        return Failed(f"未知明细类型：{kind}")
    timing = ctx.services.timing.read()
    cache = []

    def erp():
        if not cache:
            cache.append(_client(ctx))
        return cache[0]

    collected = await audit.collect(ctx, timing, erp)
    if not collected["prepared"]:
        if collected["candidates"] and collected["price_failed"] == collected["candidates"]:
            return Failed(f"全部候选缺少价格来源：{collected['price_reason']}")
        if not collected["readback_only"]:
            return Succeeded("无需调整")
    stats = {"submitted": 0, "verified": 0, "document": 0, "unknown": 0, "excel": []}
    if collected["prepared"]:
        authorized = submit.allow_submit()
        stats = await submit.submit(ctx, erp, collected["prepared"],
                                    allow_submit=authorized, max_pages=audit.MAX_PAGES)
        if not authorized:
            if stats["excel"]:
                return NeedsReview("allow_submit=false，Excel 已生成待人工提交："
                                   + "；".join(stats["excel"]))
            return Succeeded("无需调整")
    result = await readback.readback(ctx, item.sid, max_pages=audit.MAX_PAGES)
    unknown = result["unknown"] + len(result["errors"])
    document = stats["document"] + result["document"]
    if unknown:
        detail = result["errors"][0] if result["errors"] else "页面仍未确认"
        return NeedsReview(f"回读未确认 {unknown} 条：{detail}")
    if document:
        return NeedsReview(f"部分候选需证明文件：{document} 条")
    if stats["submitted"]:
        return Succeeded(f"提交 {stats['submitted']} 条，回读一致")
    if result["verified"]:
        return Succeeded(f"回读 {result['verified']} 条，一致")
    return Succeeded("无需调整")
