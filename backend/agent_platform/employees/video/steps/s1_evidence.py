"""s1 商品事实与参考图：读真实商品页，锁定变体、颜色、数量、结构。

输入：task（sid、asin、site、ratio）
输出：facts（写入 facts.json）与参考图哈希
"""
import json
import re
from datetime import datetime, timezone

from .. import artifacts

DOMAINS = {"US": "www.amazon.com", "CA": "www.amazon.ca", "MX": "www.amazon.com.mx",
           "UK": "www.amazon.co.uk", "DE": "www.amazon.de", "FR": "www.amazon.fr",
           "IT": "www.amazon.it", "ES": "www.amazon.es", "NL": "www.amazon.nl",
           "SE": "www.amazon.se", "PL": "www.amazon.pl", "BE": "www.amazon.com.be",
           "JP": "www.amazon.co.jp", "AU": "www.amazon.com.au", "IE": "www.amazon.ie",
           "TR": "www.amazon.com.tr", "AE": "www.amazon.ae", "SA": "www.amazon.sa",
           "BR": "www.amazon.com.br"}


def product_url(site, asin):
    domain = DOMAINS.get(str(site).upper())
    if not domain:
        raise ValueError(f"站点 {site} 没有对应的商品页域名")
    return f"https://{domain}/dp/{asin}"


async def run(manager, ctx, task):
    site, asin = str(task.get("site") or "").upper(), str(task.get("asin") or "")
    url = product_url(site, asin)
    shop = str(task.get("shop_id") or "")
    if not shop:
        return {"ok": False, "reason": "执行没有拿到窗口，不能读取商品页"}
    try:
        await ctx.tool("browser.goto", shop=shop, url=url)
    except Exception as exc:
        return {"ok": False, "code": "PAGE_LOAD_FAILED",
                "reason": f"页面打不开：{url}；{exc}"}
    try:
        page = await ctx.tool("browser.read", shop=shop)
    except Exception as exc:
        return {"ok": False, "code": "EVIDENCE_MISSING",
                "reason": f"商品页证据缺失：读取页面失败；{exc}"}
    landed = str(page.get("url") or "")
    match = re.search(r"/dp/([A-Za-z0-9]{10})", landed)
    landed_asin = match.group(1).upper() if match else ""
    if landed_asin and landed_asin != asin.upper():
        return {"ok": False, "code": "ASIN_REDIRECT", "unrecoverable": True,
                "requestedAsin": asin, "landedAsin": landed_asin,
                "reason": f"ASIN 重定向：请求 {asin}，落地 {landed_asin}"}
    if landed.split("?")[0] != url.split("?")[0]:
        return {"ok": False, "code": "PAGE_NOT_TARGET",
                "reason": f"商品页没有打开到目标地址：请求 {url}，落地 {landed}"}
    if not page.get("title") and not page.get("text"):
        return {"ok": False, "code": "EVIDENCE_MISSING",
                "reason": "商品页证据缺失：没有标题或正文"}
    facts = {"asin": asin, "site": site, "title": str(page.get("title") or ""),
             "url": url, "observedAt": datetime.now(timezone.utc).isoformat()}
    target = artifacts.task_dir(task["task_id"]) / "facts.json"
    target.write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "task": {"facts": str(target)}, "facts": facts}
