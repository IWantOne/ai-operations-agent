"""成本页导航：只读脚本调用与站点切换。

切站点只在页面内点市场控件，不改域名（换域会重建会话并触发重新登录）。
窗口由 runner 借好，这里只使用 ctx.browser，不再自行借还。
"""
import json

from ...framework.results import WindowNotReady
from . import page

LOGIN_MARKERS = ("STORE_LOGIN_REQUIRED", "SELLER_SESSION_REQUIRED")


async def evaluate(ctx, script):
    try:
        raw = await ctx.browser("evaluate", expression=script, await_promise=True)
    except Exception as exc:
        if any(marker in str(exc) for marker in LOGIN_MARKERS):
            raise WindowNotReady(f"店铺窗口需要重新登录：{str(exc)[:200]}") from exc
        raise
    if not isinstance(raw, str):
        raise RuntimeError(f"页面脚本没有返回 JSON 文本：{type(raw).__name__}")
    return json.loads(raw)


async def goto_cost(ctx):
    """回到成本页；返回 Seller Central origin。"""
    current = await ctx.browser("read")
    origin = page.seller_origin(current.get("url"))
    if not origin:
        origin = page.seller_origin(await ctx.browser("home"))
    if not origin:
        raise WindowNotReady("店铺窗口不在 Seller Central；请先打开该店铺的亚马逊后台")
    await ctx.browser("goto", url=origin + "/inventory-reimbursement/cost-management")
    return origin


async def select_market(ctx, marketplace):
    """把成本页的市场控件点到目标站点，地址不动；站点没切过去就报错。"""
    result = await evaluate(ctx, page.SELECT_MARKET.replace("__INPUT__", json.dumps({
        "marketplaceId": marketplace})))
    if result.get("signin") or result.get("otp"):
        raise WindowNotReady("切换站点需要重新登录，请先在该店铺完成登录")
    if str(result.get("value")) != str(marketplace):
        raise RuntimeError(f"站点没有切换到 {marketplace}：{result}")
    return result
