"""FBA 补价：领星同商户同站点 Listing 常规售价优先，SP-API 回退。

只看同商户、同站点、精确 MSKU 的常规售价；读不到就返回原因，不猜价、不换店。
连接配置取自 ctx.services.integrations，所有外部读取都包在 ctx.call(readonly=True) 里。
"""
import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from . import bindings, markets


def _fail(reason):
    return None, reason


def _sellers_for(sellers, merchant, site, marketplace):
    """店铺目录行：OpenAPI 用数字 marketplace_id，MCP 用 country_code。"""
    rows = sellers.get("data") if isinstance(sellers, dict) else None
    if not isinstance(rows, list):
        return None
    short = str(merchant or "").split(".")[-1]
    site = str(site or "").upper()
    wanted = {"UK", "GB"} if site == "UK" else {site}
    matched = []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("seller_id")) != short:
            continue
        if "country_code" in row:
            country = str(row.get("country_code") or "").upper()
            if country in wanted and row.get("is_concept") == 0:
                matched.append(row)
        elif str(row.get("marketplace_id")) == str(marketplace):
            matched.append(row)
    return matched


def lingxing_candidate(item, sellers, response, site="", observed_at=None):
    """把领星店铺目录与 Listing 响应校验成一条售价候选；纯函数，不发请求。"""
    if not isinstance(sellers, dict) or sellers.get("success") is False:
        return _fail("领星店铺目录返回不完整")
    matches = _sellers_for(sellers, item.get("merchant"), site, item.get("marketplace"))
    if matches is None:
        return _fail("领星店铺目录返回不完整")
    if len(matches) != 1:
        return _fail("领星同商户同站点没有唯一店铺")
    sid = matches[0].get("sid")
    if not str(sid).isdigit():
        return _fail("领星店铺 sid 无效")
    msku = str(item.get("msku") or "").strip()
    if not msku:
        return _fail("缺少 MSKU，无法查询领星 Listing")
    data = response.get("data") if isinstance(response, dict) else None
    total = response.get("total") if isinstance(response, dict) else None
    if not isinstance(data, list) or response.get("success") is False:
        return _fail("领星 Listing 返回不完整")
    if not isinstance(total, int) or total != len(data):
        return _fail("领星 Listing 总数与行数不一致")
    matched = [row for row in data
               if isinstance(row, dict) and row.get("seller_sku") == msku]
    if len(matched) != 1:
        return _fail("领星没有唯一的同 MSKU Listing")
    row = matched[0]
    if str(row.get("sid")) != str(sid):
        return _fail("领星 Listing 的店铺与查询不一致")
    if str(row.get("is_delete")) != "0":
        return _fail("领星 Listing 已删除或状态未知")
    if any(item.get(key) and row.get(key) != item[key] for key in ("asin", "fnsku")):
        return _fail("领星 Listing 的 ASIN/FNSKU 与候选不一致")
    if row.get("currency_code") != item.get("currency"):
        return _fail("领星 Listing 币种与站点币种不一致")
    market = str(row.get("marketplace") or "")
    expected = markets.MPIDS.get(site)
    if expected and market.startswith("A") and market != expected:
        return _fail("领星 Listing 站点与目标站点不一致")
    if any(str(other.get("marketplace") or "") not in ("", market) for other in matched):
        return _fail("领星 Listing 站点不唯一")
    try:
        price = Decimal(str(row.get("price")))
    except (InvalidOperation, TypeError, ValueError):
        return _fail("领星售价无效")
    if not price.is_finite() or price <= 0:
        return _fail("领星售价不是正数")
    return ({"price": str(price), "currency": item["currency"],
             "observedAt": observed_at or datetime.now(timezone.utc).isoformat(),
             "evidence": f"lingxing:sid={sid}:msku={msku}:marketplace={market}",
             "listingUpdatedAt": row.get("update_time") or row.get("updateTime"),
             "source": "LINGXING_LISTING_PRICE"}, "")


def _lingxing_client(services):
    """按只读连接配置构造领星客户端；API 与 MCP 两种传输都保留。"""
    settings = services.integrations.read("lingxing")
    timeout = services.timing.read()["integration_timeout_seconds"]
    if settings.get("transport") == "mcp":
        from ...connectors.lingxing_mcp import LingxingMcpClient
        return LingxingMcpClient(settings.get("mcp_url", ""), settings.get("mcp_key", ""), timeout)
    from ...connectors.lingxing import LingxingClient
    return LingxingClient(settings["base_url"], settings["app_id"], settings["app_secret"], timeout)


async def _lingxing(ctx, merchant, item, site):
    """领星优先：店铺目录定位唯一 sid，再按 MSKU 精确查 Listing。"""
    try:
        client = _lingxing_client(ctx.services)
    except ValueError as exc:
        return _fail(f"领星未配置：{exc}")
    try:
        sellers = await ctx.call(asyncio.to_thread, client.sellers, readonly=True)
    except Exception as exc:
        return _fail(f"领星店铺目录读取失败：{exc}")
    matches = _sellers_for(sellers, merchant, site, item.get("marketplace"))
    if matches is None:
        return _fail("领星店铺目录返回不完整")
    if len(matches) != 1:
        return _fail("领星同商户同站点没有唯一店铺")
    sid = matches[0].get("sid")
    if not str(sid).isdigit():
        return _fail("领星店铺 sid 无效")
    msku = str(item.get("msku") or "").strip()
    if not msku:
        return _fail("缺少 MSKU，无法查询领星 Listing")
    try:
        response = await ctx.call(asyncio.to_thread, client.listings, sid, [msku], readonly=True)
    except Exception as exc:
        return _fail(f"领星 Listing 查询失败：{exc}")
    return lingxing_candidate(dict(item, merchant=merchant), sellers, response, site)


async def _sp_api(ctx, erp, merchant, site, item):
    """SP-API 回退：经智易飞透传读取同店铺、同站点 listing 的常规售价。"""
    try:
        store = await ctx.call(asyncio.to_thread, bindings.resolve, erp, merchant, site,
                               readonly=True)
    except Exception as exc:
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
        return _fail(f"SP-API 售价查询失败：{exc}")
    body = response.get("body")
    if not isinstance(body, dict):
        return _fail("SP-API 售价响应不是对象")
    if body.get("sku") != msku:
        return _fail("SP-API 返回的 SKU 与候选不一致")
    marketplace_id = store["marketplaceId"]
    summaries = [row for row in body.get("summaries") or []
                 if row.get("marketplaceId") == marketplace_id]
    if len(summaries) != 1:
        return _fail("SP-API 未返回唯一的市场摘要")
    summary = summaries[0]
    if summary.get("asin") != item.get("asin") or summary.get("fnSku") != item.get("fnsku"):
        return _fail("SP-API 返回的 ASIN/FNSKU 与候选不一致")
    offers = [row for row in (body.get("attributes") or {}).get("purchasable_offer") or []
              if row.get("marketplace_id") == marketplace_id and row.get("audience") == "ALL"]
    if len(offers) != 1:
        return _fail("SP-API 未返回唯一的常规售价")
    if offers[0].get("currency") != item.get("currency"):
        return _fail("SP-API 售价币种与站点币种不一致")
    prices = offers[0].get("our_price") or []
    if len(prices) != 1:
        return _fail("SP-API 售价不唯一")
    schedule = prices[0].get("schedule") or []
    if len(schedule) != 1 or set(schedule[0]) != {"value_with_tax"}:
        return _fail("SP-API 售价结构需要人工核对")
    try:
        price = Decimal(str(schedule[0]["value_with_tax"]))
    except (InvalidOperation, KeyError, TypeError):
        return _fail("SP-API 售价无效")
    if not price.is_finite() or price <= 0:
        return _fail("SP-API 售价不是正数")
    return ({"price": str(price), "currency": item["currency"],
             "observedAt": datetime.now(timezone.utc).isoformat(),
             "evidence": f"sid={store['sid']} path={path} marketplaceIds={marketplace_id}",
             "listingUpdatedAt": summary.get("lastUpdatedDate"),
             "source": "SP_API_LISTING_PRICE"}, "")


async def lookup(ctx, erp, merchant, site, item):
    """先领星、失败或无价再 SP-API；两者都失败时返回合并原因。"""
    listing, lingxing_reason = await _lingxing(ctx, merchant, item, site)
    if listing:
        return listing, ""
    listing, sp_reason = await _sp_api(ctx, erp, merchant, site, item)
    if listing:
        return listing, ""
    return None, f"领星：{lingxing_reason}；SP-API：{sp_reason}"


async def lookup_many(ctx, erp, merchant, site, items):
    """按同商户同站点批量补价：领星每批最多 10 个 MSKU，其余回退 SP-API。"""
    results = {item["fnsku"]: (None, "") for item in items}
    pending = list(items)
    lingxing_reason = ""
    client = None
    try:
        client = _lingxing_client(ctx.services)
    except ValueError as exc:
        lingxing_reason = f"领星未配置：{exc}"
    if client is not None:
        try:
            sellers = await ctx.call(asyncio.to_thread, client.sellers, readonly=True)
        except Exception as exc:
            lingxing_reason = f"领星店铺目录读取失败：{exc}"
            sellers = None
        if sellers is not None:
            matches = _sellers_for(sellers, merchant, site, items[0].get("marketplace"))
            sid = str(matches[0].get("sid")) if matches and len(matches) == 1 else ""
            if matches is None:
                lingxing_reason = "领星店铺目录返回不完整"
            elif not sid.isdigit():
                lingxing_reason = "领星同商户同站点没有唯一店铺"
            else:
                by_msku = {item["msku"]: item for item in pending if item.get("msku")}
                for offset in range(0, len(by_msku), 10):
                    chunk = list(by_msku)[offset:offset + 10]
                    try:
                        response = await ctx.call(
                            asyncio.to_thread, client.listings, sid, chunk, readonly=True)
                    except Exception as exc:
                        lingxing_reason = f"领星 Listing 查询失败：{exc}"
                        break
                    for msku in chunk:
                        item = by_msku[msku]
                        listing, reason = lingxing_candidate(item, sellers, response, site)
                        if listing:
                            results[item["fnsku"]] = (listing, "")
                        elif not results[item["fnsku"]][1]:
                            results[item["fnsku"]] = (None, f"领星：{reason}")
                pending = [item for item in pending if results[item["fnsku"]][0] is None]
    for item in pending:
        listing, reason = await _sp_api(ctx, erp, merchant, site, item)
        if listing:
            results[item["fnsku"]] = (listing, "")
        else:
            prefix = results[item["fnsku"]][1]
            results[item["fnsku"]] = (None, f"{prefix}；SP-API：{reason}" if prefix
                                      else f"领星：{lingxing_reason or '未取到售价'}；SP-API：{reason}")
    return results
