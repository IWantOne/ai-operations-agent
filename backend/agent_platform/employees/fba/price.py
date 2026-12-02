"""FBA 补价：智易飞 ERP Listing 缓存价优先，SP-API 回退。

只取同店铺、同站点的常规售价（`price`，不含 `salePrice`/`listPrice`）；
读不到就返回原因，不猜价、不换店。ERP 与 SP-API 都由 ctx.services 的智易飞接入发出，
所有外部读取都包在 ctx.call(readonly=True) 里。

ERP Listing 缓存来自智易飞每天 02:00 同步的 Amazon Listing 全量报告，接口不含
marketplaceId、B2B 标识和更新时间，只能按「负数店铺 sid + 站点国家码 + MSKU」匹配。

返回值统一是 ``(listing, reason, not_found, no_price)``：

- ``not_found``：ERP 与 SP-API 都明确没有该 MSKU —— 商品不在/已下架，计数“下架跳过”；
- ``no_price``：两侧同时明确“没有可用售价”—— ERP 无行/已删除/常规售价为 0，
  且 SP-API 是 404 / 目标站点无摘要 / 摘要存在但 purchasable_offer 与 offers 都为空 ——
  计数“无价跳过”，不算失败（用户 2026-11-23 确认价格确实为 0 的商品跳过）。
- 其余（目标站点摘要多条、负价或无法解析、网络/超时、接口异常码）仍是价格异常。
"""
import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from urllib.parse import quote

from ...framework.results import classify
from . import bindings, markets

# 明确“商品不在/已下架”的两种来源；其他原因不得归入。
ERP_NOT_FOUND = "智易飞没有对应 Listing"
SP_API_NOT_FOUND = "SP-API 404：Listing 不存在"
SP_API_NO_OFFER = "SP-API 无售价（purchasable_offer 与 offers 均空）"
SP_API_NO_SUMMARY = "SP-API 目标站点无摘要"

# 智易飞 ERP 自有接口：Listing 价格分页查询（按 MSKU 精确匹配，单次最多 500 个）。
LISTING_PAGE = "/api/open/erp/system/listing/page"
ERP_LISTING_BATCH = 500
ERP_SOURCE = "ERP_LISTING_PRICE"


def _fail(reason, *, not_found=False, no_price=False):
    """(listing, reason, not_found, no_price)；两个标记只由下面列出的明确条件置 True。"""
    return None, reason, not_found, no_price


def _body_summary(exc, limit=500):
    body = getattr(exc, "body", None)
    if body is None:
        return ""
    text = body if isinstance(body, str) else json.dumps(
        body, ensure_ascii=False, default=str)
    text = " ".join(text.split())
    return text[:limit] + ("…（截断）" if len(text) > limit else "")


def _reason(prefix, exc):
    body = _body_summary(exc)
    return f"{prefix}：{exc}" + (f"；返回：{body}" if body else "")


async def _erp_listing_rows(ctx, erp, merchant, site, msukus):
    """取 ERP Listing 缓存行：返回 ``(sid, rows, reason)``，取不到时 reason 非空。

    店铺 sid 已经唯一对应一个站点，查询只用 sids 过滤；``countries`` 传站点码会过滤成 0 行
    （ERP 里存的是中文国名），所以不传。
    """
    if not msukus:
        return "", [], ""
    if not markets.site_code(site):
        return "", [], f"无法识别站点：{site or '空'}"
    try:
        store = await ctx.call(asyncio.to_thread, bindings.resolve, erp, merchant, site,
                               readonly=True)
    except Exception as exc:
        action = classify(exc)
        if action is not None:
            raise action from exc
        return "", [], f"读取智易飞店铺授权目录失败：{exc}"
    if not store:
        return "", [], "该商户在该站点没有唯一的已授权店铺"
    sid = str(store.get("sid") or "").strip()
    if not sid.startswith("-") or not sid[1:].isdigit():
        return "", [], "智易飞店铺 sid 必须是负数"
    rows = []
    for offset in range(0, len(msukus), ERP_LISTING_BATCH):
        chunk = msukus[offset:offset + ERP_LISTING_BATCH]
        query = {"searchType": "MSKU", "keywords": "\n".join(chunk), "matchMode": "EXACT",
                 "sids": sid, "pageNum": 1, "pageSize": max(50, len(chunk))}
        try:
            response = await ctx.call(asyncio.to_thread, erp.api, "GET", LISTING_PAGE, None,
                                      query, readonly=True)
        except Exception as exc:
            action = classify(exc)
            if action is not None:
                raise action from exc
            return sid, [], f"智易飞 Listing 查询失败：{exc}"
        body = response.get("body") if isinstance(response, dict) else None
        if not isinstance(body, dict) or body.get("code") not in (0, "0"):
            message = body.get("message") if isinstance(body, dict) else str(body)[:200]
            return sid, [], f"智易飞 Listing 查询失败：{message}"
        data = body.get("data") or {}
        page = data.get("list") if isinstance(data, dict) else None
        if not isinstance(page, list):
            return sid, [], "智易飞 Listing 返回结构异常"
        rows.extend(page)
    return sid, rows, ""


def erp_listing_candidate(item, sid, rows):
    """用 ERP Listing 缓存行匹配同店铺、同 MSKU 的常规售价（`price`）。"""
    msku = str(item.get("msku") or "").strip()
    if not msku:
        return _fail("缺少 MSKU，无法查询 Listing")
    matched = [row for row in rows if isinstance(row, dict)
               and str(row.get("sid")) == sid
               and row.get("sellerSku") == msku]
    if not matched:
        return _fail(ERP_NOT_FOUND, not_found=True, no_price=True)
    if len(matched) > 1:
        return _fail("智易飞有多个同 MSKU Listing")
    row = matched[0]
    erp_fnsku = str(row.get("fnsku") or "").strip()
    if not erp_fnsku:
        return _fail(f"智易飞 Listing 缺少 FNSKU：msku={msku}")
    if erp_fnsku != str(item.get("fnsku") or "").strip():
        return _fail(f"智易飞 Listing 的 FNSKU 与候选不一致：msku={msku} "
                     f"页面={item.get('fnsku')} ERP={erp_fnsku}")
    currency = str(row.get("currencyCode") or "").strip()
    if not currency:
        return _fail("智易飞 Listing 缺少币种")
    if item.get("currency") and currency != item["currency"]:
        return _fail("智易飞 Listing 币种与站点币种不一致")
    try:
        price = Decimal(str(row.get("price")))
    except (InvalidOperation, TypeError, ValueError):
        return _fail("智易飞常规售价无效")
    if not price.is_finite():
        return _fail("智易飞常规售价无效")
    if price < 0:
        return _fail("智易飞常规售价为负数")
    if price == 0:
        return _fail("智易飞常规售价为 0", no_price=True)
    return ({"price": str(price), "currency": currency,
             "observedAt": datetime.now(timezone.utc).isoformat(),
             "evidence": f"erp-listing:sid={sid}:msku={msku}:"
                         f"market={row.get('countryName') or row.get('marketplace') or ''}"
                         f":source=daily-02:00",
             "listingUpdatedAt": None, "source": ERP_SOURCE}, "", False, False)


async def _sp_api(ctx, erp, merchant, site, item):
    """SP-API 回退：经智易飞透传读取同店铺、同站点 listing 的常规售价。"""
    try:
        store = await ctx.call(asyncio.to_thread, bindings.resolve, erp, merchant, site,
                               readonly=True)
    except Exception as exc:
        action = classify(exc)
        if action is not None:
            raise action from exc
        return _fail(f"读取智易飞店铺授权目录失败：{exc}")
    if not store:
        return _fail("该商户在该站点没有唯一的已授权店铺")
    seller = store["amazonSellerId"]
    msku = str(item.get("msku") or "").strip()
    if not seller or not msku:
        return _fail("缺少 sellerId 或 MSKU，无法查询售价")
    if store.get("currency") and item.get("currency") != store["currency"]:
        return _fail("店铺币种与候选币种不一致")
    path = f"/listings/2021-08-01/items/{quote(seller, safe='')}/{quote(msku, safe='')}"
    try:
        response = await ctx.call(
            asyncio.to_thread, erp.request, sid=store["sid"], api_type="sp-api", method="GET",
            path=path, query={"marketplaceIds": store["marketplaceId"],
                              "includedData": "summaries,attributes,offers"},
            readonly=True)
    except Exception as exc:
        if getattr(exc, "status", None) in (404, "404"):
            return _fail(SP_API_NOT_FOUND, not_found=True, no_price=True)
        action = classify(exc)
        if action is not None:
            raise action from exc
        return _fail(f"SP-API 售价查询失败：{exc}")
    body = response.get("body")
    if not isinstance(body, dict):
        return _fail("SP-API 售价响应不是对象")
    if body.get("sku") != msku:
        return _fail("SP-API 返回的 SKU 与候选不一致")
    marketplace_id = store["marketplaceId"]
    summaries = [row for row in body.get("summaries") or []
                 if row.get("marketplaceId") == marketplace_id]
    if not summaries:
        return _fail(SP_API_NO_SUMMARY, no_price=True)
    if len(summaries) > 1:
        return _fail("SP-API 目标站点摘要多条")
    summary = summaries[0]
    if str(summary.get("fnSku") or "").strip() != str(item.get("fnsku") or "").strip():
        return _fail(f"SP-API 返回的 FNSKU 与候选不一致：msku={msku} "
                     f"页面={item.get('fnsku')} SP-API={summary.get('fnSku')}")
    offers_all = [row for row in (body.get("attributes") or {}).get("purchasable_offer") or []
                  if row.get("marketplace_id") == marketplace_id]
    if not offers_all and not (body.get("offers") or []):
        # 原文验证：这两处同时为空时，SP-API 确实没有售价，与“无价”一致。
        return _fail(SP_API_NO_OFFER, no_price=True)
    all_offers = [row for row in offers_all if row.get("audience") == "ALL"]
    if len(all_offers) > 1:
        return _fail("SP-API 未返回唯一的常规售价")
    if all_offers:
        offer, basis = all_offers[0], "ALL"
    else:
        b2b_offers = [row for row in offers_all if row.get("audience") == "B2B"]
        if not b2b_offers:
            return _fail("SP-API 未返回常规售价")
        if len(b2b_offers) != 1:
            return _fail(f"B2B 价不唯一：{msku}")
        offer, basis = b2b_offers[0], "B2B"
    if offer.get("currency") != item.get("currency"):
        if basis == "B2B":
            return _fail(f"B2B 价币种与站点不一致：{msku}")
        return _fail("SP-API 售价币种与站点币种不一致")
    prices = offer.get("our_price") or []
    if len(prices) != 1:
        return _fail(f"B2B 价不唯一：{msku}" if basis == "B2B" else "SP-API 售价不唯一")
    schedule = prices[0].get("schedule") or []
    if len(schedule) != 1 or set(schedule[0]) != {"value_with_tax"}:
        return _fail(f"B2B 价不唯一：{msku}" if basis == "B2B"
                     else "SP-API 售价结构需要人工核对")
    try:
        price = Decimal(str(schedule[0]["value_with_tax"]))
    except (InvalidOperation, KeyError, TypeError):
        return _fail(f"B2B 价不唯一：{msku}" if basis == "B2B" else "SP-API 售价无效")
    if not price.is_finite():
        return _fail(f"B2B 价不唯一：{msku}" if basis == "B2B" else "SP-API 售价无效")
    if price < 0:
        return _fail(f"B2B 价不唯一：{msku}" if basis == "B2B" else "SP-API 售价为负数")
    if price == 0:
        return _fail(f"B2B 价不唯一：{msku}" if basis == "B2B" else "SP-API 售价不是正数")
    return ({"price": str(price), "currency": item["currency"],
             "observedAt": datetime.now(timezone.utc).isoformat(),
             "evidence": f"sid={store['sid']} path={path} marketplaceIds={marketplace_id} "
                         f"audience={basis}",
             "listingUpdatedAt": summary.get("lastUpdatedDate"),
             "priceBasis": basis,
             "source": "SP_API_LISTING_PRICE"}, "", False, False)


def _sp_reason(reason):
    """SP-API 原因只加一次前缀：常量本身已带 SP-API 时原样用，避免“SP-API：SP-API 404”。"""
    return reason if reason.startswith("SP-API") else f"SP-API：{reason}"


async def lookup(ctx, erp, merchant, site, item):
    """先 ERP Listing 缓存价、失败或无价再 SP-API；两侧同时无价才算“无价跳过”。"""
    results = await lookup_many(ctx, erp, merchant, site, [item])
    return results[item["fnsku"]]


async def lookup_many(ctx, erp, merchant, site, items):
    """按同商户同站点批量补价：一次 ERP 查询最多 500 个 MSKU，其余回退 SP-API。

    返回 ``{fnsku: (listing, reason, not_found, no_price)}``；not_found 与 no_price
    都要求两侧同时成立，其他原因一律 False。
    """
    results = {item["fnsku"]: (None, "", False, False) for item in items}
    msukus = [str(item.get("msku") or "").strip() for item in items]
    msukus = [msku for msku in msukus if msku]
    sid, rows = "", []
    erp_reason = ""
    if msukus:
        sid, rows, erp_reason = await _erp_listing_rows(ctx, erp, merchant, site, msukus)
    by_msku = {item["msku"]: item for item in items if item.get("msku")}
    if rows:
        for msku, item in by_msku.items():
            listing, reason, missing, no_price = erp_listing_candidate(item, sid, rows)
            results[item["fnsku"]] = (
                listing, f"智易飞：{reason}" if reason else "", missing, no_price)
    hint = erp_reason or (f"智易飞：{ERP_NOT_FOUND}" if rows else "")
    for item in items:
        if results[item["fnsku"]][0] is not None:
            continue
        listing, reason, sp_missing, sp_no_price = await _sp_api(
            ctx, erp, merchant, site, item)
        if listing:
            results[item["fnsku"]] = (listing, "", False, False)
            continue
        prefix = results[item["fnsku"]][1]
        results[item["fnsku"]] = (
            None,
            f"{prefix}；{_sp_reason(reason)}" if prefix
            else f"智易飞：{hint or '未取到售价'}；{_sp_reason(reason)}",
            results[item["fnsku"]][2] and sp_missing,
            results[item["fnsku"]][3] and sp_no_price)
    return results
