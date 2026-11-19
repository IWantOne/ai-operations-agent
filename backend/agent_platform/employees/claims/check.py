"""索赔核验：读页面事实、比对来源、锁定缺件与 Case 状态。

只读核查，结果只返回三种之一；未登录或页面身份不对交给 WindowNotReady，
业务数据问题返回 Failed，不改外部状态。
"""
import json

from . import client, materials, page, repository, rules
from ...framework.results import Failed, Succeeded, WindowNotReady
from ...tools import sellercentral as market

WINDOW_ERRORS = ("ORIGIN_MISMATCH", "IDENTITY_CHANGED",
                 "READ_FAILED_401", "READ_FAILED_403")


def _normalize(site):
    return "GB" if str(site or "").upper() in {"UK", "GB"} else str(site or "").upper()


async def evaluate(ctx, script, *, readonly):
    """页面脚本结果统一解析；账号/身份变化当窗口问题，其他异常原样抛出。"""
    try:
        raw = await ctx.call(ctx.browser, "evaluate", expression=script,
                             await_promise=True, readonly=readonly)
    except WindowNotReady:
        raise
    except Exception as exc:
        text = str(exc)
        if any(token in text for token in WINDOW_ERRORS):
            raise WindowNotReady(text) from exc
        raise
    if not isinstance(raw, str):
        raise RuntimeError(f"页面脚本没有返回 JSON 文本：{type(raw).__name__}")
    return json.loads(raw)


def page_origin(state, site):
    """卖家中心标签的实际域名；EU 账号可能停在 .co.uk 而所选站点是 DE。

    站点正确性交给页面返回的 identity（merchant/marketplace/site）判定，
    不把来源站点反推成固定域名，否则欧洲账号会被 ORIGIN_MISMATCH 拦住。
    """
    host = str((state or {}).get("host") or "")
    if host.startswith("sellercentral."):
        return f"https://{host}"
    return rules.origin_of(site)


def blocked(store, claim, reason):
    """记业务受阻原因，并按“是否永久失败”返回 Failed。"""
    repository.mark(store, claim["id"], "BLOCKED", reason)
    if reason in rules.PERMANENT_REASONS:
        return Failed(reason)
    return Failed(f"{reason}，可稍后人工重跑")


def verify(claim, result):
    """页面事实与来源证据逐项比对，返回第一个问题；全部一致返回空串。"""
    identity = result.get("identity") or {}
    eligibility = result.get("eligibility") or {}
    items = result.get("items") or []
    if _normalize(identity.get("site")) != _normalize(claim["site"]):
        return f"当前窗口站点 {identity.get('site')} 与来源站点 {claim['site']} 不一致"
    if claim["marketplace_id"] and identity.get("marketplaceId") != claim["marketplace_id"]:
        return "当前窗口商城与已核验商城不一致"
    if claim["merchant_id"] and identity.get("merchantId") != claim["merchant_id"]:
        return "当前窗口商户与已核验商户不一致"
    if eligibility.get("shipmentId") != claim["shipment_id"]:
        return "页面货件与来源货件不一致"
    inquiry = eligibility.get("inquiry") or {}
    if inquiry.get("caseId"):
        return f"该货件已有 Case {inquiry['caseId']}"
    if inquiry.get("inquiryStatus") != "OPEN":
        return f"调查状态为 {inquiry.get('inquiryStatus')}，不是 OPEN"
    if not eligibility.get("eligible"):
        return "亚马逊标记该货件不符合调查资格"
    if not eligibility.get("hasDiscrepancy"):
        return "亚马逊没有返回差异"
    if not eligibility.get("wmsrAllowed"):
        return "该货件当前不允许发起收货差异调查"
    shortage_rows = [row for row in items if row.get("totalDiscrepancyQuantity", 0) < 0]
    if not shortage_rows:
        return "页面差异里没有短缺行"
    if any(row.get("caseId") for row in shortage_rows):
        return "短缺行里已有 Case，不重复开案"
    if any(not row.get("eligibleForResearch") for row in shortage_rows):
        return "存在不可调查的短缺行"
    if sum(-int(row["totalDiscrepancyQuantity"]) for row in shortage_rows) != claim["shortage_quantity"]:
        return (f"页面短缺合计 {sum(-int(row['totalDiscrepancyQuantity']) for row in shortage_rows)} "
                f"与来源短缺 {claim['shortage_quantity']} 不一致")
    return ""


async def prepare(ctx, claim, login_wait):
    """登录并切到来源站点；返回 (页面状态, 问题原因)。"""
    site = "UK" if claim["site"] == "GB" else claim["site"]
    marketplace_id = market.CODE_IDS.get(site)
    if not marketplace_id:
        return None, f"站点 {claim['site'] or '空'} 没有对应的 Seller Central 地址"
    try:
        state, _code = await market.prepare(ctx, marketplace_id, login_wait)
    except WindowNotReady:
        raise
    except Exception as exc:
        text = str(exc)
        if any(token in text for token in ("登录态失效", "停在亚马逊", "ORIGIN_MISMATCH")):
            raise WindowNotReady(text) from exc
        raise
    if state.get("gate") != "LOGGED_IN":
        raise WindowNotReady(
            f"店铺没有完成登录（{state.get('gate')}），{login_wait} 秒内未等到紫鸟自动登录")
    return state, ""


def claim_of(store, item):
    target = str((item.payload or {}).get("claim_id") or "")
    if not target.isdigit():
        return None
    return repository.by_id(store, int(target))


async def check(item, ctx):
    """核验一条索赔：数量、页面身份/资格/短缺、材料；成功写 VERIFIED。"""
    store = ctx.services.store
    claim = claim_of(store, item)
    if claim is None:
        return Failed("索赔台账不存在或条目缺少 claim_id")
    problem = rules.quantity_problem({
        "shippedQuantity": claim["shipped_quantity"],
        "receivedQuantity": claim["received_quantity"],
        "shortageQuantity": claim["shortage_quantity"]})
    if problem:
        return blocked(store, claim, problem)
    login_wait = ctx.services.timing.read()["login_wait_seconds"]
    state, problem = await prepare(ctx, claim, login_wait)
    if problem:
        return blocked(store, claim, problem)
    result = await evaluate(ctx, page.READ.replace(
        "__INPUT__", json.dumps({"origin": page_origin(state, claim["site"]),
                                 "shipmentId": claim["shipment_id"]})), readonly=True)
    problem = verify(claim, result)
    inquiry = (result.get("eligibility") or {}).get("inquiry") or {}
    case_id = str(inquiry.get("caseId") or "")
    if case_id and problem == f"该货件已有 Case {case_id}":
        # 人工已经开过案：不再重复开案，直接沿用并交给回填收口。
        repository.mark(store, claim["id"], "SUBMITTED", f"沿用亚马逊已有 Case {case_id}",
                        status="SUBMITTED_PENDING", case_id=case_id,
                        inquiry_status=str(inquiry.get("inquiryStatus") or ""))
        ctx.log("claim_adopted", {"claim": claim["source_claim_id"],
                                  "shipment": claim["shipment_id"], "caseId": case_id})
        return Succeeded(f"已有 Case {case_id}")
    if problem:
        return blocked(store, claim, problem)
    base_url = ctx.services.integrations.read("effiseller")["base_url"]
    text, files, problem = await materials.fetch(ctx, client.build(ctx), claim, base_url)
    if problem:
        return blocked(store, claim, problem)
    identity = result.get("identity") or {}
    repository.save_attachments(store, claim["id"], files)
    repository.mark(store, claim["id"], "VERIFIED", "",
                    merchant_id=identity.get("merchantId", ""),
                    marketplace_id=identity.get("marketplaceId", ""),
                    claim_text=text,
                    evidence=json.dumps({"identity": identity,
                                         "shortageRows": len([row for row in result["items"]
                                                              if row.get("totalDiscrepancyQuantity", 0) < 0]),
                                         "attachments": [entry["name"] for entry in files]})[:20000])
    ctx.log("claim_verified", {"claim": claim["source_claim_id"],
                               "shipment": claim["shipment_id"],
                               "attachments": len(files), "text": bool(text)})
    return Succeeded("核验通过")
