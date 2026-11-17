"""FBA 成本回查：只复查未确认的尝试，不重新上传。

提交后 60 秒内没读到的行进入这里，按配置的间隔重复回查；
确认成功才结束，需要证明文件的按规则跳过，其余保留未知等下一轮。
"""
import json
from collections import OrderedDict

from . import browser, page, repository, rules
from .browser import evaluate


def _groups(rows):
    groups = OrderedDict()
    for row in rows:
        key = (row["sid"], row["merchant"], row["marketplace"], row["currency"])
        groups.setdefault(key, []).append(row)
    return groups


def _mark(manager, row, verdict, batch_id, observed_at):
    payload = json.dumps(verdict, ensure_ascii=False)
    state = "VERIFIED" if verdict["state"] == "SUBMISSION_ACCEPTED" else (
        "DOCUMENT_REQUIRED" if verdict["state"] == "DOCUMENT_REQUIRED" else "UNKNOWN")
    repository.update_attempt(manager, row["id"], state=state, readback=payload)
    business_key = rules.business_key(row["merchant"], row["marketplace"], row["fnsku"])
    if state == "VERIFIED":
        repository.mark_candidate(manager, business_key, "APPROVED", "")
        repository.add_observation(manager, {
            "business_key": business_key, "merchant": row["merchant"],
            "marketplace": row["marketplace"], "fnsku": row["fnsku"],
            "currency": row["currency"], "kind": "SELLER", "amount": row["target"],
            "evidence": f"readback:{batch_id}", "observed_at": observed_at})
    elif state == "DOCUMENT_REQUIRED":
        repository.mark_candidate(manager, business_key, "SKIPPED_DOCUMENT_REQUIRED", "需证明文件")
    else:
        repository.mark_candidate(manager, business_key, "UNKNOWN",
                                  verdict.get("reason") or "回查未确认")
    return state


def register(manager):
    async def readback(ctx):
        limit = int(ctx.input.get("limit", 200))
        max_groups = int(ctx.input.get("max_groups", 5))
        rows = repository.readback_attempts(manager, limit)
        if not rows:
            return {"groups": 0, "checked": 0, "verified": 0, "unknown": 0}
        max_pages = int(ctx.input.get("max_pages", 40))
        checked = verified = unknown = document = 0
        groups = list(_groups(rows).items())[:max_groups]
        for (sid, merchant, marketplace, currency), items in groups:
            try:
                lease = await ctx.step_window(sid)
            except Exception as exc:
                ctx.log("fba_readback_checked", {
                    "sid": sid, "market": marketplace, "rows": len(items),
                    "error": str(exc)[:200]})
                continue
            shop = lease["shop_id"]
            try:
                await browser.goto_cost(ctx, shop)
                await browser.select_market(ctx, shop, marketplace)
                catalog = await evaluate(ctx, shop, page.CATALOG)
                entry = next((item for item in catalog["marketplaces"]
                              if item["id"] == marketplace), None)
                if not entry or merchant not in entry["merchants"]:
                    raise RuntimeError("当前账号的市场/商户与回查记录不一致")
                await evaluate(ctx, shop, page.SCOPE.replace("__INPUT__", json.dumps({
                    "marketplaceId": marketplace, "merchantId": merchant})))
                answer = await evaluate(ctx, shop, page.READBACK.replace("__INPUT__", json.dumps({
                    "marketplaceId": marketplace, "merchantId": merchant,
                    "fnskus": [row["fnsku"] for row in items], "maxPages": max_pages})))
                found = answer.get("found") or {}
                observed_at = answer.get("observedAt") or ""
                group_verified = 0
                for row in items:
                    item = {"fnsku": row["fnsku"], "asin": row["asin"],
                            "msku": row["msku"], "currency": currency}
                    verdict = rules.verdict(found.get(row["fnsku"]), item, row["target"])
                    verdict["observedAt"] = observed_at
                    state = _mark(manager, row, verdict, row["batch_id"], observed_at)
                    checked += 1
                    verified += state == "VERIFIED"
                    document += state == "DOCUMENT_REQUIRED"
                    unknown += state == "UNKNOWN"
                    group_verified += state == "VERIFIED"
                ctx.log("fba_readback_checked", {
                    "sid": sid, "market": marketplace, "rows": len(items),
                    "verified": group_verified,
                    "truncated": answer.get("truncatedSources") or [],
                    "scanned": answer.get("scannedItems")})
                for batch_id in {row["batch_id"] for row in items}:
                    if repository.batch_pending(manager, batch_id) == 0:
                        counts = repository.batch_counts(manager, batch_id)
                        status = "VERIFIED" if counts.get("VERIFIED") and not counts.get("UNKNOWN") \
                            else "UNKNOWN"
                        repository.update_batch(manager, batch_id, status=status)
            except Exception as exc:
                ctx.log("fba_readback_checked", {
                    "sid": sid, "market": marketplace, "rows": len(items),
                    "error": str(exc)[:200]})
            finally:
                try:
                    await ctx.release(lease["id"])
                except Exception:
                    pass
        return {"groups": len(groups), "checked": checked, "verified": verified,
                "document": document, "unknown": unknown}

    manager.register("fba.readback", readback)
