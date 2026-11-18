"""FBA 成本核查：逐站点切换后读取 Amazon 成本候选，写入候选台账。

只读：不点页面、不导出模板、不提交。台账按（商户+站点+FNSKU）唯一，重复核查只更新判定；
观察到的现有成本、批准成本与模板金额进入历史下限，后续提交不得低于它们。
"""
import asyncio
import json
from datetime import datetime, timezone

from . import browser, markets, page, price, repository, rules
from .browser import evaluate
from ...tools.effiseller import build_client
from ...workqueue import notify


def item_of(marketplace_id, merchant, row, observed_at, evidence):
    currency = str(row.get("rmsCostCurrencyCode") or "")
    provided = row.get("rmsCostProvidedBy")
    low_confidence = row.get("isLowConfidenceAspCost")
    raw_cost = row.get("rmsCost")
    recommendation = raw_cost if provided == "AMAZON" and low_confidence is False else None
    missing = recommendation is None and provided == "AMAZON" and low_confidence is True \
        and bool(evidence)
    return {
        "merchant": merchant, "marketplace": marketplace_id,
        "msku": row.get("msku"), "asin": row.get("asin"), "fnsku": row.get("fnsku"),
        "currency": currency,
        "amazonCostSummary": row,
        "amazonCostSummaryEvidence": evidence,
        "amazonCostSummaryObservedAt": observed_at,
        "amazonRecommendation": recommendation,
        "amazonRecommendationMissingVerified": missing,
        "amazonCurrentCostMissingVerified": missing and raw_cost in (None, "", 0),
    }


def observe(manager, item):
    """把本次看到的 AMAZON 成本与批准成本记成历史下限。"""
    summary = item["amazonCostSummary"]
    base = {"business_key": rules.business_key(item["merchant"], item["marketplace"], item["fnsku"]),
            "merchant": item["merchant"], "marketplace": item["marketplace"],
            "fnsku": item["fnsku"], "currency": item["currency"],
            "evidence": item["amazonCostSummaryEvidence"],
            "observed_at": item["amazonCostSummaryObservedAt"]}
    raw = summary.get("rmsCost")
    if summary.get("rmsCostProvidedBy") == "AMAZON" and raw not in (None, ""):
        try:
            value = rules.amount(raw)
        except ValueError:
            value = None
        if value is not None and value > 0:
            repository.add_observation(manager, {**base, "kind": "AMAZON", "amount": str(value)})
    latest = summary.get("latestCostStatus")
    if isinstance(latest, dict) and latest.get("status") == "APPROVED" \
            and latest.get("rmsCost") not in (None, ""):
        try:
            value = rules.amount(latest["rmsCost"])
        except ValueError:
            value = None
        if value is not None and value > 0:
            repository.add_observation(manager, {**base, "kind": "APPROVED", "amount": str(value)})


def _upsert(manager, item, decision, observed_at):
    key = decision.get("businessKey") or rules.business_key(
        item["merchant"], item["marketplace"], item["fnsku"])
    summary = item["amazonCostSummary"]
    return repository.upsert_candidate(manager, {
        "business_key": key, "merchant": item["merchant"], "marketplace": item["marketplace"],
        "fnsku": item["fnsku"], "asin": str(item["asin"] or ""), "msku": str(item["msku"] or ""),
        "currency": item["currency"], "before_cost": str(summary.get("rmsCost") or ""),
        "baseline": decision.get("baseline", ""), "candidate": decision.get("candidate", ""),
        "baseline_source": decision.get("baselineSource", ""),
        "state": decision.get("state", ""), "reason": decision.get("reason", ""),
        "policy_version": decision.get("policyVersion", ""), "observed_at": observed_at,
    })


def _merchant_for(catalog, market):
    """同一市场只有一个商户，或当前选中的市场唯一选中了目录里的某个商户。"""
    merchants = market["merchants"]
    if len(merchants) == 1:
        return merchants[0]
    if market["id"] == catalog.get("current"):
        selected = catalog.get("selected") or []
        if len(selected) == 1 and selected[0] in merchants:
            return selected[0]
    return None


def register(manager):
    async def audit(ctx):
        sid = str(ctx.input.get("sid") or "").strip()
        if not sid:
            raise ValueError("需要指定店铺 sid")
        max_pages = int(ctx.input.get("max_pages", 40))
        max_markets = int(ctx.input.get("max_markets", 20))
        timing = manager.timing_settings.read()
        fresh = timing["fba_current_cost_max_age_seconds"]
        source_age = timing["fba_cost_source_max_age_seconds"]
        lease = await ctx.step_window(sid)
        shop = lease["shop_id"]
        erp = build_client(manager)
        try:
            origin = await browser.goto_cost(ctx, shop)
            catalog = await evaluate(ctx, shop, page.CATALOG)
            prepared = blocked = rows_total = added = 0
            skipped_markets = []
            for entry in catalog["marketplaces"][:max_markets]:
                market = entry
                if market["id"] != catalog.get("current"):
                    if len(market["merchants"]) != 1:
                        skipped_markets.append({"marketplace": market["id"],
                                                "reason": "同站点有多个商户，需要先在该站点唯一选中"})
                        continue
                    try:
                        await browser.select_market(ctx, shop, market["id"])
                    except Exception as exc:
                        skipped_markets.append({"marketplace": market["id"],
                                                "reason": f"站点未切换：{str(exc)[:80]}"})
                        continue
                    catalog = await evaluate(ctx, shop, page.CATALOG)
                    market = next((item for item in catalog["marketplaces"]
                                   if item["id"] == entry["id"]), entry)
                merchant = _merchant_for(catalog, market)
                if not merchant:
                    skipped_markets.append({"marketplace": market["id"],
                                            "reason": "同站点有多个商户，需要先唯一选中"})
                    continue
                try:
                    await evaluate(ctx, shop, page.SCOPE.replace("__INPUT__", json.dumps({
                        "marketplaceId": market["id"], "merchantId": merchant})))
                except Exception as exc:
                    if "STORE_LOGIN_REQUIRED" in str(exc):
                        raise
                    skipped_markets.append(
                        {"marketplace": market["id"],
                         "reason": f"页面范围校验未通过：{str(exc)[:80]}"})
                    continue
                observed_at = datetime.now(timezone.utc).isoformat()
                data = await evaluate(ctx, shop, page.SUMMARY.replace("__INPUT__", json.dumps({
                    "marketplaceId": market["id"], "merchantId": merchant,
                    "maxPages": max_pages})))
                evidence = (f"{origin}/inventory-reimbursement/api/v1/cost-management/"
                            f"inventoryCostSummary?marketplaceId={market['id']}"
                            f"&merchantCustomerId={merchant}&costValueSource=AMAZON"
                            f"&status=NO_UPDATE_REQUESTED&observedAt={observed_at}")
                site = markets.site_code(market.get("label"))
                candidates = []
                for row in data.get("items") or []:
                    if not row.get("fnsku"):
                        continue
                    rows_total += 1
                    item = item_of(market["id"], merchant, row, observed_at, evidence)
                    if repository.attempt_exists(manager, merchant, market["id"], item["fnsku"]):
                        decision = {"businessKey": rules.business_key(
                            merchant, market["id"], item["fnsku"]),
                            "policyVersion": rules.POLICY, "state": "READBACK_ONLY",
                            "reason": "已有提交记录，只回查"}
                        added += _upsert(manager, item, decision, observed_at)
                        notify(manager, "fba", decision["businessKey"],
                               label=f"{market['id']} {item['fnsku']}", sid=sid,
                               payload={"business_key": decision["businessKey"], "sid": sid})
                        blocked += 1
                        continue
                    observe(manager, item)
                    candidates.append(item)
                proposals = {item["fnsku"]: rules.plan(item, max_source_age=source_age)
                             for item in candidates}
                needs = [item for item in candidates
                         if proposals[item["fnsku"]].get("state") == "NEEDS_PRICE_SOURCE"]
                if needs:
                    listings = await asyncio.to_thread(
                        price.lookup_many, manager, erp, merchant, site, needs)
                    for item in needs:
                        listing, price_reason = listings.get(item["fnsku"], (None, ""))
                        if listing:
                            item["listingPrice"] = listing
                            proposals[item["fnsku"]] = rules.plan(item, max_source_age=source_age)
                        elif price_reason:
                            proposals[item["fnsku"]] = {**proposals[item["fnsku"]],
                                                        "reason": price_reason}
                for item in candidates:
                    key = rules.business_key(merchant, market["id"], item["fnsku"])
                    decision = rules.checked_candidate(
                        item, proposals[item["fnsku"]], fresh_cost_age=fresh,
                        floors=repository.floors(manager, key))
                    added += _upsert(manager, item, decision, observed_at)
                    notify(manager, "fba", key, label=f"{market['id']} {item['fnsku']}",
                           sid=sid, payload={"business_key": key, "sid": sid})
                    if decision.get("state") == "PREPARED_NOT_SUBMITTED":
                        prepared += 1
                        ctx.log("fba_candidate_prepared", {
                            "marketplace": market["id"], "fnsku": item["fnsku"],
                            "before": str(item["amazonCostSummary"].get("rmsCost")),
                            "candidate": decision.get("candidate")})
                    else:
                        blocked += 1
            ctx.log("fba_audited", {"shop": shop, "markets": len(catalog["marketplaces"]),
                                     "rows": rows_total, "prepared": prepared, "blocked": blocked,
                                     "added": added, "skippedMarkets": skipped_markets[:20]})
            return {"markets": len(catalog["marketplaces"]), "rows": rows_total,
                    "prepared": prepared, "blocked": blocked, "added": added,
                    "skipped": len(skipped_markets)}
        finally:
            try:
                await ctx.release(lease["id"])
            except Exception:
                pass

    manager.register("fba.pull", audit)
