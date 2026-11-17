"""成本页导航：只读脚本调用与站点切换。

切站点只在页面内点市场控件，不改域名（换域会重建会话并触发重新登录）。
"""
import json

from . import page


async def evaluate(ctx, shop, script):
    raw = await ctx.tool("browser.evaluate", shop=shop, expression=script, await_promise=True)
    if not isinstance(raw, str):
        raise RuntimeError(f"页面脚本没有返回 JSON 文本：{type(raw).__name__}")
    return json.loads(raw)


async def goto_cost(ctx, shop):
    """回到成本页；返回 Seller Central origin。"""
    current = await ctx.tool("browser.read", shop=shop)
    origin = page.seller_origin(current.get("url"))
    if not origin:
        origin = page.seller_origin(await ctx.tool("browser.home", shop=shop))
    if not origin:
        raise RuntimeError("店铺窗口不在 Seller Central；请先打开该店铺的亚马逊后台")
    await ctx.tool("browser.goto", shop=shop,
                   url=origin + "/inventory-reimbursement/cost-management")
    return origin


async def select_market(ctx, shop, marketplace):
    """把成本页的市场控件点到目标站点，地址不动；站点没切过去就报错。"""
    result = await evaluate(ctx, shop, page.SELECT_MARKET.replace("__INPUT__", json.dumps({
        "marketplaceId": marketplace})))
    if result.get("signin") or result.get("otp"):
        raise RuntimeError("切换站点需要重新登录，请先在该店铺完成登录")
    if str(result.get("value")) != str(marketplace):
        raise RuntimeError(f"站点没有切换到 {marketplace}：{result}")
    return result
