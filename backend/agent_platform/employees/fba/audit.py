"""FBA 成本核查：逐站点切换后读取 Amazon 成本候选，写入候选台账。

只读：不点页面、不导出模板、不提交。台账按（商户+站点+FNSKU）唯一，重复核查只更新判定；
观察到的现有成本、批准成本与模板金额进入历史下限，后续提交不得低于它们。
"""
import json
from datetime import datetime, timezone

from . import markets, page, price, repository, rules
from .browser import evaluate

MAX_PAGES = 40
MAX_MARKETS = 20


def item_of(marketplace_id, merchant, row, observed_at, evidence, sid=""):
    currency = str(row.get("rmsCostCurrencyCode") or "")
    provided = row.get("rmsCostProvidedBy")
    low_confidence = row.get("isLowConfidenceAspCost")
    raw_cost = row.get("rmsCost")
    recommendation = raw_cost if provided == "AMAZON" and low_confidence is False else None
    missing = recommendation is None and provided == "AMAZON" and low_confidence is True \
        and bool(evidence)
    return {
        "sid": str(sid or ""), "merchant": merchant, "marketplace": marketplace_id,
        "msku": row.get("msku"), "asin": row.get("asin"), "fnsku": row.get("fnsku"),
        "currency": currency,
        "amazonCostSummary": row,
        "amazonCostSummaryEvidence": evidence,
        "amazonCostSummaryObservedAt": observed_at,
        "amazonRecommendation": recommendation,
        "amazonRecommendationMissingVerified": missing,
        "amazonCurrentCostMissingVerified": missing and raw_cost in (None, "", 0),
    }


def observe(store, item):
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
            repository.add_observation(store, {**base, "kind": "AMAZON", "amount": str(value)})
    latest = summary.get("latestCostStatus")
    if isinstance(latest, dict) and latest.get("status") == "APPROVED" \
            and latest.get("rmsCost") not in (None, ""):
        try:
            value = rules.amount(latest["rmsCost"])
        except ValueError:
            value = None
        if value is not None and value > 0:
            repository.add_observation(store, {**base, "kind": "APPROVED", "amount": str(value)})


def _upsert(store, item, decision, observed_at):
    key = decision.get("businessKey") or rules.business_key(
        item["merchant"], item["marketplace"], item["fnsku"])
    summary = item["amazonCostSummary"]
    return repository.upsert_candidate(store, {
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


async def collect(ctx, timing, erp, origin, marketplace):
    """读成本页并按 rules 生成候选；只处理本条明细自己的站点。

    一条明细 = 一个（紫鸟账号, marketplaceId）；成本页目录里其它站点属于别的明细，
    在这里一起读会把本店铺的 sid 拿去查别站的 MSKU（领星 0 行 / SP-API 404），
    所以按目录 label 对照 marketplaceId 只留目标站点。
    """
    store = ctx.services.store
    fresh = timing["fba_current_cost_max_age_seconds"]
    source_age = timing["fba_cost_source_max_age_seconds"]
    catalog = await evaluate(ctx, page.CATALOG)
    targets = [entry for entry in catalog["marketplaces"]
               if markets.MPIDS.get(markets.site_code(entry.get("label"))) == marketplace]
    if len(targets) != 1:
        return {"matched": False, "markets": len(catalog["marketplaces"]), "rows": 0,
                "candidates": 0, "prepared": [], "readback_only": 0, "existing": 0,
                "delisted": 0, "no_price": 0, "no_price_skus": [], "price_error": 0,
                "other": 0, "price_failed_items": [],
                "b2b": 0, "reason": "", "skipped": 0,
                "added": 0}
    site = markets.SITES[marketplace]
    rows_total = added = 0
    readback_only = blocked = existing = delisted = no_price = price_error = other = 0
    prepared = []
    price_failed = []
    no_price_skus = []
    b2b = 0
    blocked_reasons = []
    skipped_markets = []
    planned = []
    for entry in targets:
        market = entry
        merchant = _merchant_for(catalog, market)
        if not merchant:
            skipped_markets.append({"marketplace": market["id"],
                                    "reason": "同站点有多个商户，需要先唯一选中"})
            continue
        observed_at = datetime.now(timezone.utc).isoformat()
        data = await evaluate(ctx, page.SUMMARY.replace("__INPUT__", json.dumps({
            "marketplaceId": market["id"], "merchantId": merchant,
            "maxPages": MAX_PAGES})))
        evidence = (f"{origin}/inventory-reimbursement/api/v1/cost-management/"
                    f"inventoryCostSummary?marketplaceId={market['id']}"
                    f"&merchantCustomerId={merchant}&costValueSource=AMAZON"
                    f"&status=NO_UPDATE_REQUESTED&observedAt={observed_at}")
        market_candidates = []
        for row in data.get("items") or []:
            if not row.get("fnsku"):
                continue
            rows_total += 1
            item = item_of(market["id"], merchant, row, observed_at, evidence,
                           sid=getattr(ctx.item, "sid", ""))
            if repository.attempt_exists(store, merchant, market["id"], item["fnsku"]):
                decision = {"businessKey": rules.business_key(
                    merchant, market["id"], item["fnsku"]),
                    "policyVersion": rules.POLICY, "state": "READBACK_ONLY",
                    "reason": "已有提交记录，只回查"}
                added += _upsert(store, item, decision, observed_at)
                readback_only += 1
                blocked += 1
                continue
            observe(store, item)
            market_candidates.append(item)
        proposals = {item["fnsku"]: rules.plan(item, max_source_age=source_age)
                     for item in market_candidates}
        needs = [item for item in market_candidates
                 if proposals[item["fnsku"]].get("state") == "NEEDS_PRICE_SOURCE"]
        ctx.step("price")
        if needs:
            listings = await price.lookup_many(ctx, erp(), merchant, site, needs)
            for item in needs:
                listing, price_reason, price_not_found, price_no_price = listings.get(
                    item["fnsku"], (None, "", False, False))
                if listing:
                    item["listingPrice"] = listing
                    if listing.get("priceBasis") == "B2B":
                        b2b += 1
                        ctx.log("fba_price_b2b", {"fnsku": item["fnsku"],
                                                  "msku": item.get("msku"),
                                                  "price": listing.get("price"),
                                                  "currency": listing.get("currency")})
                    proposals[item["fnsku"]] = rules.plan(item, max_source_age=source_age)
                elif price_reason:
                    proposals[item["fnsku"]] = {**proposals[item["fnsku"]],
                                                "reason": price_reason,
                                                "priceNotFound": price_not_found,
                                                "priceNoPrice": price_no_price}
        for item in market_candidates:
            key = rules.business_key(merchant, market["id"], item["fnsku"])
            decision = rules.checked_candidate(
                item, proposals[item["fnsku"]], fresh_cost_age=fresh,
                floors=repository.floors(store, key))
            added += _upsert(store, item, decision, observed_at)
            planned.append(item)
            if decision.get("state") == "PREPARED_NOT_SUBMITTED":
                prepared.append(key)
                ctx.log("fba_candidate_prepared", {
                    "marketplace": market["id"], "fnsku": item["fnsku"],
                    "before": str(item["amazonCostSummary"].get("rmsCost")),
                    "candidate": decision.get("candidate")})
            else:
                blocked += 1
                state = decision.get("state")
                reason = decision.get("reason") or state or ""
                if state == "NEEDS_PRICE_SOURCE":
                    if decision.get("priceNotFound"):
                        delisted += 1
                    elif decision.get("priceNoPrice"):
                        # 两侧都明确“没有可用售价”：不算失败，计数并列 SKU。
                        no_price += 1
                        no_price_skus.append(item.get("msku") or item["fnsku"])
                    else:
                        price_error += 1
                        price_failed.append((str(item.get("msku") or item["fnsku"]),
                                             reason or "缺少价格来源"))
                elif state == "EXCLUDED_BY_SKILL" and reason in ("已有成本申请或争议", "已有成本申请"):
                    existing += 1
                    blocked_reasons.append(reason)
                else:
                    other += 1
                    blocked_reasons.append(reason)
    ctx.log("fba_audited", {"shop": ctx.shop_id, "markets": len(catalog["marketplaces"]),
                            "rows": rows_total, "prepared": len(prepared),
                            "blocked": blocked, "readback_only": readback_only,
                            "existing": existing, "delisted": delisted,
                            "no_price": no_price, "no_price_skus": no_price_skus[:40],
                            "price_error": price_error, "other": other,
                            "added": added, "b2b": b2b, "skippedMarkets": skipped_markets[:20]})
    return {"matched": True, "markets": len(targets), "rows": rows_total,
            "candidates": len(planned), "prepared": prepared,
            "readback_only": readback_only, "existing": existing,
            "delisted": delisted, "no_price": no_price, "no_price_skus": no_price_skus,
            "price_error": price_error, "other": other,
            "price_failed_items": price_failed,
            "b2b": b2b,
            "reason": blocked_reasons[0] if blocked_reasons else "",
            "skipped": len(skipped_markets), "added": added}
