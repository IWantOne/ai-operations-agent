"""索赔核验：读页面事实、比对来源、锁定缺件与 Case 状态。"""
import asyncio
import json
import time

from . import client, materials, page, repository, rules
from ...tools import sellercentral as market


def _normalize(site):
    return "GB" if str(site or "").upper() in {"UK", "GB"} else str(site or "").upper()


async def evaluate(ctx, shop, script):
    raw = await ctx.tool("browser.evaluate", shop=shop, expression=script, await_promise=True)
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


def selection(manager, inputs, limit):
    """本轮要核验的索赔：指定记录优先，其次待核验，最后按间隔自动重试受阻。"""
    target = inputs.get("claim_id")
    if target is not None:
        row = repository.by_id(manager, int(target))
        return [row] if row and row["step"] in {"INBOX", "BLOCKED"} else []
    timing = manager.timing_settings.read()
    now = time.time()
    retries = repository.retry_candidates(
        manager, now - timing["claim_blocked_retry_seconds"],
        now - timing["claim_text_retry_seconds"], limit,
        rules.retryable, rules.text_blocked)
    rows = repository.by_step(manager, "INBOX", limit)
    if inputs.get("retry_blocked"):
        return (retries + rows)[:limit]
    return (rows + retries)[:limit]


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


def _save_attachments(manager, claim, files):
    repository.save_attachments(manager, claim["id"], files)


def _mark(manager, claim, step, reason, execution_id=None, **changes):
    repository.mark(manager, claim["id"], step, reason, execution_id, **changes)


def register(manager):
    async def check(ctx):
        limit = int(ctx.input.get("limit", 3))
        rows = selection(manager, ctx.input, limit)
        if not rows:
            ctx.log("claim_checked", {"checked": 0, "reason": "没有待核验或可重试的索赔来源"})
            return {"checked": 0, "verified": 0, "blocked": 0, "adopted": 0}
        erp = client.build(manager)
        base_url = manager.integration_settings.read("effiseller")["base_url"]
        login_wait = manager.timing_settings.read()["login_wait_seconds"]
        verified = blocked = adopted = 0

        def mark(claim, step, reason, **changes):
            _mark(manager, claim, step, reason, ctx.id, **changes)

        # 同一店铺的索赔放在一起处理：一个店铺只借一次窗口，整店铺处理完再归还。
        rows = sorted(rows, key=lambda row: (str(row["sid"]), row["id"]))
        lease, lease_sid = None, None
        try:
            for claim in rows:
                site = "UK" if claim["site"] == "GB" else claim["site"]
                marketplace_id = market.CODE_IDS.get(site)
                if not marketplace_id:
                    mark(claim, "BLOCKED", f"站点 {claim['site'] or '空'} 没有对应的 Seller Central 地址")
                    blocked += 1
                    continue
                try:
                    if str(claim["sid"]) != lease_sid:
                        if lease is not None:
                            try:
                                await ctx.release(lease["id"])
                            except Exception:
                                pass
                        lease, lease_sid = None, None
                        lease = await ctx.step_window(claim["sid"])
                        lease_sid = str(claim["sid"])
                    shop = lease["shop_id"]
                except Exception as exc:
                    lease, lease_sid = None, None
                    mark(claim, "BLOCKED", f"申请店铺窗口失败：{exc}")
                    blocked += 1
                    continue
                try:
                    state, _code = await market.prepare(ctx, shop, marketplace_id, login_wait)
                    if state.get("gate") != "LOGGED_IN":
                        mark(claim, "BLOCKED",
                             f"店铺没有完成登录（{state.get('gate')}），{login_wait} 秒内未等到紫鸟自动登录")
                        blocked += 1
                        continue
                    result = await evaluate(ctx, shop, page.READ.replace(
                        "__INPUT__", json.dumps({"origin": page_origin(state, claim["site"]),
                                                 "shipmentId": claim["shipment_id"]})))
                    problem = verify(claim, result)
                    inquiry = (result.get("eligibility") or {}).get("inquiry") or {}
                    case_id = str(inquiry.get("caseId") or "")
                    if case_id and problem == f"该货件已有 Case {case_id}":
                        # 人工已经开过案：不再重复开案，直接沿用并交给回填收口。
                        mark(claim, "SUBMITTED", f"沿用亚马逊已有 Case {case_id}",
                             status="SUBMITTED_PENDING", case_id=case_id,
                             inquiry_status=str(inquiry.get("inquiryStatus") or ""))
                        ctx.log("claim_adopted", {"claim": claim["source_claim_id"],
                                                   "shipment": claim["shipment_id"],
                                                   "caseId": case_id})
                        adopted += 1
                        continue
                    if problem:
                        mark(claim, "BLOCKED", problem, evidence=json.dumps(result)[:20000])
                        blocked += 1
                        continue
                    text, files, problem = await asyncio.to_thread(
                        materials.fetch, manager, erp, claim, base_url)
                    if problem:
                        mark(claim, "BLOCKED", problem, evidence=json.dumps(result)[:20000])
                        blocked += 1
                        continue
                    identity = result.get("identity") or {}
                    _save_attachments(manager, claim, files)
                    mark(claim, "VERIFIED", "",
                         merchant_id=identity.get("merchantId", ""),
                         marketplace_id=identity.get("marketplaceId", ""),
                         claim_text=text,
                         evidence=json.dumps({"identity": identity,
                                              "shortageRows": len([row for row in result["items"]
                                                                   if row.get("totalDiscrepancyQuantity", 0) < 0]),
                                              "attachments": [item["name"] for item in files]})[:20000])
                    ctx.log("claim_verified", {"claim": claim["source_claim_id"],
                                                "shipment": claim["shipment_id"],
                                                "attachments": len(files), "text": bool(text)})
                    verified += 1
                except Exception as exc:
                    mark(claim, "BLOCKED", f"核验失败：{exc}")
                    blocked += 1
        finally:
            if lease is not None:
                try:
                    await ctx.release(lease["id"])
                except Exception:
                    pass
        ctx.log("claim_checked", {"checked": len(rows), "verified": verified,
                                   "blocked": blocked, "adopted": adopted})
        return {"checked": len(rows), "verified": verified, "blocked": blocked, "adopted": adopted}

    manager.register("claims.check", check)
