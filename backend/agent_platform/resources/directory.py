"""店铺目录：sid → 紫鸟 browserId。

运行时只有一条转换：

- 正数 sid：``store_binding`` 一行一个 sid，直接取 ``browser_id``；
- 负数 sid：先用 ``sid_link`` 换成对应的正数 sid，再走同一条转换；
- 取到的 ``browser_id`` 必须在 ``store_info``（紫鸟当前账号）里；不在就是绑定过期，报错等人重绑。

``brand`` / ``account_name`` 只在建立绑定时用来划组（同一个 browserId 绑定同品牌的多个 sid），
解析时不参与：账号名后缀（-US/-UK/-MX）和站点都不决定归属。

``store_mapping`` 是旧的 ERP 导出快照，不参与解析。``amazon_store`` 是智易飞授权目录，
只作为登记负数 sid 的原料。
"""
import time


def _positive_sid(store, sid):
    row = store.one("SELECT positive_sid FROM sid_link WHERE negative_sid=?", (sid,))
    return str(row["positive_sid"]) if row else ""


def account_for(store, sid):
    """sid → 当前有效的紫鸟 browserId；没有绑定或绑定过期时直接报错，不猜账号。

    负数 sid 可以直接绑在 ``store_binding`` 里（沃尔玛这类没有领星 sid 的店铺），
    也可以先经 ``sid_link`` 换成对应的正数 sid 再查。
    """
    text = str(sid or "").strip()
    if not text:
        raise ValueError("店铺 sid 为空")
    row = store.one("SELECT browser_id FROM store_binding WHERE sid=?", (text,))
    if not row and text.startswith("-"):
        positive = _positive_sid(store, text)
        if positive:
            row = store.one("SELECT browser_id FROM store_binding WHERE sid=?", (positive,))
    if not row:
        raise ValueError(f"sid={text} 在 store_binding 里没有绑定紫鸟账号")
    browser_id = str(row["browser_id"] or "").strip()
    if not browser_id:
        raise ValueError(f"sid={text} 的绑定没有 browserId")
    if not store.one("SELECT 1 FROM store_info WHERE shop_id=?", (browser_id,)):
        raise ValueError(f"sid={text} 绑定的紫鸟账号 {browser_id} 已不在紫鸟店铺列表，请重新绑定")
    return browser_id


def refresh_amazon_stores(store, erp):
    """从智易飞刷新亚马逊店铺目录；结构异常时保留旧数据并抛错。"""
    body = erp.api("GET", "/api/open/amazon/erp-ads/store/auth/enabled-stores").get("body")
    rows = body.get("data") if isinstance(body, dict) else None
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("智易飞店铺授权目录为空或结构异常")
    now = time.time()
    with store.transaction():
        for row in rows:
            if row.get("sid") is None or not row.get("id"):
                continue
            store.execute(
                "INSERT INTO amazon_store (store_id,sid,account_id,seller_name,amazon_seller_id,"
                "marketplace_id,marketplace,currency_code,region,platform,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(store_id) DO UPDATE SET "
                "sid=excluded.sid,account_id=excluded.account_id,seller_name=excluded.seller_name,"
                "amazon_seller_id=excluded.amazon_seller_id,marketplace_id=excluded.marketplace_id,"
                "marketplace=excluded.marketplace,currency_code=excluded.currency_code,"
                "region=excluded.region,platform=excluded.platform,updated_at=excluded.updated_at",
                (str(row["id"]), str(row["sid"]), str(row.get("accountId") or ""),
                 str(row.get("sellerName") or ""), str(row.get("amazonSellerId") or ""),
                 str(row.get("marketplaceId") or ""), str(row.get("marketplace") or ""),
                 str(row.get("currencyCode") or ""), str(row.get("region") or ""),
                 str(row.get("platform") or ""), now))
    return len(rows)
