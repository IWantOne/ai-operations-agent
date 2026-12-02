"""FBA 明细：一次借窗完成登录切站、成本核查、提交与回读，并记录最近核价日期。"""
from ...framework.results import Failed, NeedsReview, Succeeded, status_of
from ...tools import sellercentral as market
from ...tools import sellercentral_login as login
from . import audit, browser, readback, repository, submit


def _client(ctx):
    """智易飞客户端只从 ctx.services（只读连接配置）构造，不在员工里读配置。"""
    from ...tools.effiseller import client_for
    return client_for(ctx.services)


def _skipped(collected):
    """被跳过条目的计数；下架跳过只统计领星无 Listing + SP-API 404 同时成立的条目。"""
    parts = [f"已有申请 {collected['existing']}", f"回读 {collected['readback_only']}",
             f"下架跳过 {collected['delisted']}"]
    if collected.get("no_price"):
        skus = "、".join(str(value) for value in collected.get("no_price_skus") or [])
        parts.append(f"无价跳过 {collected['no_price']}" + (f"（{skus}）" if skus else ""))
    if collected.get("b2b"):
        parts.append(f"B2B 价 {collected['b2b']} 条")
    if collected["other"]:
        parts.append(f"其他跳过 {collected['other']}")
    return "、".join(parts)


PRICE_REASON_LIMIT = 3       # 明细原因里最多展开几类价格异常
PRICE_MSKU_LIMIT = 20        # 每类原因下列几个 MSKU，其余只给数量


def _blocked(collected):
    """价格异常必须停下报告，不当作“无需调整”。

    按原因归组，原因只写一次，后面跟受影响的 MSKU；同类异常不重复整句。
    """
    if not collected["price_error"]:
        return None
    groups = {}
    for msku, reason in collected.get("price_failed_items") or []:
        groups.setdefault(reason or "缺少价格来源", []).append(msku)
    parts = []
    for reason, msukus in list(groups.items())[:PRICE_REASON_LIMIT]:
        shown = "、".join(msukus[:PRICE_MSKU_LIMIT])
        more = f" 等 {len(msukus)} 个" if len(msukus) > PRICE_MSKU_LIMIT else ""
        parts.append(f"{reason} → {shown}{more}")
    if len(groups) > PRICE_REASON_LIMIT:
        parts.append(f"等 {len(groups)} 类原因")
    return Failed(f"价格来源异常 {collected['price_error']} 条（未算下架）：" + "；".join(parts))


async def _audit(item, ctx, marketplace):
    """一条明细的实际核价；返回终态结果，借窗/网络等可重试异常原样抛出。"""
    timing = ctx.services.timing.read()
    cache = []

    def erp():
        if not cache:
            cache.append(_client(ctx))
        return cache[0]

    try:
        origin, problem = await browser.goto_cost(ctx, marketplace, timing["login_wait_seconds"])
        if problem is not None:
            return problem
        collected = await audit.collect(ctx, timing, erp, origin, marketplace)
        if not collected["matched"]:
            return Succeeded("站点无成本页")
        problem = _blocked(collected)
        if problem is not None:
            return problem
        if not collected["prepared"]:
            return Succeeded(f"无需调整：{_skipped(collected)}")
        stats = {"submitted": 0, "verified": 0, "document": 0, "unknown": 0}
        stats = await submit.submit(ctx, erp, collected["prepared"], origin, marketplace,
                                    max_pages=audit.MAX_PAGES)
        ctx.step("readback")
        result = await readback.readback(ctx, item.sid, origin, marketplace,
                                         max_pages=audit.MAX_PAGES)
        unknown = result["unknown"]
        document = stats["document"] + result["document"]
        if unknown:
            return NeedsReview(f"回读未确认 {unknown} 条")
        if document:
            return NeedsReview(f"部分候选需证明文件：{document} 条")
        if stats["submitted"]:
            return Succeeded(f"提交 {stats['submitted']} 条，回读一致；{_skipped(collected)}")
        if result["verified"]:
            return Succeeded(f"回读 {result['verified']} 条，一致；{_skipped(collected)}")
        return Succeeded(f"无需调整：{_skipped(collected)}")
    except login.LoginNeedsReview as exc:
        # PageGuard 口径：Passkey/凭证错误不再自动重试，转人工核验。
        return NeedsReview(str(exc))
    except login.SellerPageUnavailable as exc:
        return Failed(str(exc))


async def run(item, ctx):
    payload = item.payload or {}
    kind = payload.get("kind")
    if kind != "audit":
        return Failed(f"未知明细类型：{kind}")
    marketplace = str(payload.get("marketplace") or "")
    if marketplace not in market.MARKET_CODES:
        return Failed(f"明细缺少有效站点码：{marketplace or '空'}")
    account = str(payload.get("account") or "")
    if not account:
        return Failed("明细缺少账号（account）")
    result = await _audit(item, ctx, marketplace)
    # 只有终态才写“今天已核过”；借窗/网络回队尾时不写，今天还能再跑。
    repository.mark_audited(ctx.services.store, account, marketplace,
                            repository.today(), status_of(result))
    return result
