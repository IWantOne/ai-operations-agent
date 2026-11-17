"""FBA 店铺身份：从智易飞的店铺授权目录取「商户 → ERP sid / 市场编号 / 币种」。

目录接口：GET /api/open/amazon/erp-ads/store/auth/enabled-stores（应用凭据即可）。
返回行含 sid、sellerName、amazonSellerId、marketplaceId（SP-API 编号）、marketplace、currencyCode。
这里的 sid 是亚马逊店铺编号（负数）；正数 sid 属于领星店铺，不用于 SP-API。
"""
from . import markets

DIRECTORY = "/api/open/amazon/erp-ads/store/auth/enabled-stores"


def directory(erp):
    body = erp.api("GET", DIRECTORY).get("body")
    rows = body.get("data") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError("智易飞店铺授权目录结构异常")
    return [row for row in rows
            if row.get("sid") is not None and row.get("amazonSellerId") and row.get("marketplaceId")]


def resolve(erp, merchant, site):
    """按商户与站点找唯一可用店铺；找不到或有歧义返回 None。"""
    code = markets.site_code(site)
    target = markets.MPIDS.get(code)
    short = str(merchant or "").split(".")[-1]
    if not target or not short:
        return None
    hits = [row for row in directory(erp)
            if str(row.get("amazonSellerId")) == short and row.get("marketplaceId") == target]
    if len(hits) != 1:
        return None
    row = hits[0]
    return {"sid": row["sid"], "amazonSellerId": row["amazonSellerId"],
            "marketplaceId": row["marketplaceId"], "currency": row.get("currencyCode", ""),
            "sellerName": row.get("sellerName", "")}
