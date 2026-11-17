"""FBA 成本判定：候选筛选、两条金额公式、只增不减与证据时效。纯函数。

规则来自 2026-09-20 的 amazon-fba-cost-update 执行版及用户后续确认：
- 有 Amazon 推荐金额：推荐 × 1.3；
- 无推荐金额：同商户同站点常规售价 × 0.35（领星优先、SP-API 回退；新框架当前只接 SP-API）；
- 目标必须严格高于现有成本、最新批准金额和全部历史下限，且现有成本证据足够新。
"""
import hashlib
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

POLICY = "amazon-cost-first-increase-only-v4-amazon1.3"
AMAZON_MULTIPLIER = Decimal("1.3")
SALE_MULTIPLIER = Decimal("0.35")
TWO_PLACES = Decimal("0.01")
JP_MARKETPLACES = frozenset({"A1VC38T7YXB528"})
ALLOWED_STATUS = ("APPROVED", "NO_UPDATE_REQUESTED")
PRICE_SOURCES = ("LINGXING_LISTING_PRICE", "SP_API_LISTING_PRICE")


def money(value):
    if isinstance(value, bool):
        raise ValueError("INVALID_COST")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("INVALID_COST") from None
    if not result.is_finite() or result <= 0:
        raise ValueError("INVALID_COST")
    return result


def amount(value):
    if isinstance(value, bool):
        raise ValueError("INVALID_CURRENT_COST")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("INVALID_CURRENT_COST") from None
    if not result.is_finite() or result < 0:
        raise ValueError("INVALID_CURRENT_COST")
    return result


def requested_amount(amazon_estimate=None, sale_price=None, sale_source="SP_API_LISTING_PRICE"):
    """两条金额分支；只计算，不授予提交权限。"""
    if amazon_estimate is not None:
        value, factor, basis = amazon_estimate, AMAZON_MULTIPLIER, "ORIGINAL_AMAZON_ESTIMATE"
    else:
        value, factor = sale_price, SALE_MULTIPLIER
        basis = sale_source if sale_source in PRICE_SOURCES else "SP_API_LISTING_PRICE"
    target = (money(value) * factor).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    if target <= 0:
        raise ValueError("NON_POSITIVE_TARGET")
    return {"baseline": str(money(value)), "multiplier": str(factor),
            "candidate": str(target), "baselineSource": basis}


def business_key(merchant, marketplace, fnsku):
    return hashlib.sha256("|".join((str(merchant), str(marketplace), str(fnsku))).encode()).hexdigest()


def _time(value):
    if not isinstance(value, str):
        raise ValueError("INVALID_SOURCE_TIME")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if parsed.tzinfo is None:
        raise ValueError("SOURCE_TIMEZONE_REQUIRED")
    return parsed


def fresh(observed_at, max_age, now=None):
    now = now or datetime.now(timezone.utc)
    try:
        age = (now - _time(observed_at)).total_seconds()
    except ValueError:
        return False
    return 0 <= age <= max_age


def candidate_exclusion(summary, currency):
    """候选资格：来源、币种、身份、状态、争议、置信度。返回原因或空串。"""
    if summary.get("rmsCostProvidedBy") != "AMAZON":
        return "不是 Amazon 来源"
    if not currency or summary.get("rmsCostCurrencyCode") != currency:
        return "币种不一致"
    if not all(isinstance(summary.get(key), str) and summary[key].strip() for key in ("asin", "fnsku")):
        return "缺少 ASIN/FNSKU"
    status = summary.get("latestCostStatus")
    if not isinstance(status, dict):
        return "更新状态未知"
    if status.get("disputeId") or status.get("disputedCost") is not None:
        return "已有成本申请或争议"
    if status.get("status") not in ALLOWED_STATUS:
        return f"更新状态 {status.get('status')} 不允许提交"
    if summary.get("isLowConfidenceAspCost") is not False:
        return "Amazon 金额低置信或缺失"
    try:
        money(summary.get("rmsCost"))
    except ValueError:
        return "现有成本无效"
    return ""


def verified_missing_recommendation(item):
    """页面确无推荐：低置信标记为 true 且留下缺失证据，才允许走售价 35%。"""
    summary = item.get("amazonCostSummary") or {}
    return (
        item.get("amazonRecommendation") is None
        and item.get("amazonRecommendationMissingVerified") is True
        and isinstance(item.get("amazonCostSummaryEvidence"), str)
        and bool(item["amazonCostSummaryEvidence"])
        and summary.get("rmsCostProvidedBy") == "AMAZON"
        and summary.get("isLowConfidenceAspCost") is True
        and summary.get("rmsCostCurrencyCode") == item.get("currency")
        and all(item.get(key) and summary.get(key) == item[key] for key in ("asin", "fnsku"))
    )


def existing_amazon_source(item):
    """有效 Amazon 推荐优先；隐藏的低置信金额保留为下限，不当作推荐。"""
    summary = item.get("amazonCostSummary") or {}
    raw = summary.get("rmsCost")
    if raw is None:
        return None
    current = amount(raw)
    if current == 0:
        return None
    if summary.get("rmsCostProvidedBy") != "AMAZON":
        raise ValueError("EXISTING_NON_AMAZON_COST")
    if summary.get("isLowConfidenceAspCost") is not False:
        if verified_missing_recommendation(item):
            return None
        raise ValueError("EXISTING_AMAZON_COST_REQUIRES_VERIFICATION")
    if summary.get("rmsCostCurrencyCode") != item.get("currency"):
        raise ValueError("CURRENT_COST_CURRENCY_MISMATCH")
    if not item.get("amazonCostSummaryEvidence") or not item.get("amazonCostSummaryObservedAt"):
        raise ValueError("EXISTING_AMAZON_COST_SOURCE_REQUIRED")
    return {"amount": str(current), "currency": summary["rmsCostCurrencyCode"],
            "evidence": item["amazonCostSummaryEvidence"],
            "observedAt": item["amazonCostSummaryObservedAt"]}


def plan(item, *, max_source_age, now=None):
    """一条候选的判定：返回 state / reason / 金额与业务键。不授予提交权限。"""
    now = now or datetime.now(timezone.utc)
    result = {"policyVersion": POLICY, "submissionAllowed": False, "businessCompleted": False,
              "multiplier": str(AMAZON_MULTIPLIER)}
    summary = item.get("amazonCostSummary") or {}
    latest = summary.get("latestCostStatus") if isinstance(summary, dict) else None
    latest = latest if isinstance(latest, dict) else {}
    if str(item.get("priorSubmissionState") or "").upper() == "DOCUMENT_REQUIRED" \
            or latest.get("status") == "DOCUMENT_REQUIRED":
        return {**result, "state": "SKIPPED_DOCUMENT_REQUIRED", "reason": "需证明文件，按要求跳过"}
    if not all(item.get(key) for key in ("merchant", "marketplace", "msku", "asin", "fnsku")):
        return {**result, "state": "NEEDS_IDENTITY", "reason": "缺少商户/站点/MSKU/ASIN/FNSKU"}
    result["businessKey"] = business_key(item["merchant"], item["marketplace"], item["fnsku"])
    if item.get("priorSubmissionState") and str(item["priorSubmissionState"]).upper() != "VERIFIED_NOT_SUBMITTED":
        return {**result, "state": "READBACK_ONLY", "reason": "历史已有申请，只回查"}
    currency = item.get("currency")
    if not currency:
        return {**result, "state": "NEEDS_CURRENCY", "reason": "页面没有给出成本币种"}
    recommendation = item.get("amazonRecommendation")
    source = None
    if recommendation is not None:
        source = {"amount": str(recommendation), "currency": currency,
                  "evidence": item.get("amazonCostSummaryEvidence"),
                  "observedAt": item.get("amazonCostSummaryObservedAt")}
    else:
        try:
            source = existing_amazon_source(item)
        except ValueError as exc:
            return {**result, "state": "NEEDS_AMAZON_COST_VERIFICATION", "reason": str(exc)}
        if source is None and not verified_missing_recommendation(item):
            return {**result, "state": "NEEDS_MISSING_RECOMMENDATION",
                    "reason": "页面缺少推荐金额但没有留下已核验的缺失证据"}
    if source is not None:
        reason = candidate_exclusion(summary, currency)
        if reason:
            return {**result, "state": "EXCLUDED_BY_SKILL", "reason": reason}
        if any(summary.get(key) != item[key] for key in ("asin", "fnsku")):
            return {**result, "state": "IDENTITY_MISMATCH", "reason": "页面行与请求身份不一致"}
        if not source.get("evidence") or not source.get("observedAt"):
            return {**result, "state": "NEEDS_COST_SOURCE", "reason": "缺少现有成本来源证据"}
        if not fresh(source.get("observedAt"), max_source_age, now):
            return {**result, "state": "SOURCE_STALE", "reason": "现有成本证据已过期"}
        try:
            baseline = money(source["amount"])
            if baseline != money(summary["rmsCost"]):
                return {**result, "state": "AMAZON_ESTIMATE_MISMATCH",
                        "reason": "推荐金额与页面现有成本不一致"}
            computed = requested_amount(amazon_estimate=baseline)
        except (ValueError, KeyError):
            return {**result, "state": "INVALID_COST_SOURCE", "reason": "推荐金额无效"}
        return {**result, **computed, "currency": currency, "state": "PREPARED_NOT_SUBMITTED",
                "reason": ""}
    # 无推荐金额：只有明确证据才允许走售价 35%，且必须有同商户同站点售价来源。
    if not isinstance(summary.get("latestCostStatus"), dict):
        return {**result, "state": "NEEDS_AMAZON_ELIGIBILITY_EVIDENCE",
                "reason": "缺少更新资格证据"}
    if latest.get("disputeId") or latest.get("disputedCost") is not None:
        return {**result, "state": "READBACK_ONLY", "reason": "已有成本申请"}
    if summary.get("rmsCostProvidedBy") != "AMAZON" or latest.get("status") not in ALLOWED_STATUS:
        return {**result, "state": "EXCLUDED_BY_SKILL", "reason": "来源或更新状态不允许"}
    if any(summary.get(key) != item[key] for key in ("asin", "fnsku")):
        return {**result, "state": "IDENTITY_MISMATCH", "reason": "页面行与请求身份不一致"}
    listing = item.get("listingPrice")
    if not isinstance(listing, dict):
        return {**result, "state": "NEEDS_PRICE_SOURCE",
                "reason": "缺推荐金额，需要同商户同站点售价来源"}
    if listing.get("currency") != currency:
        return {**result, "state": "NEEDS_VERIFIED_FX", "reason": "售价币种与站点币种不一致"}
    if not fresh(listing.get("observedAt"), max_source_age, now):
        return {**result, "state": "SOURCE_STALE", "reason": "售价证据已过期"}
    try:
        computed = requested_amount(sale_price=listing.get("price"),
                                    sale_source=listing.get("source"))
    except (ValueError, TypeError):
        return {**result, "state": "INVALID_LISTING_PRICE", "reason": "售价无效"}
    return {**result, **computed, "currency": currency, "state": "PREPARED_NOT_SUBMITTED",
            "reason": ""}


def floor_amount(observations):
    """历史下限：已观察到的 AMAZON 成本、批准成本与模板金额取最大。"""
    floor = Decimal(0)
    for row in observations or []:
        try:
            floor = max(floor, amount(row.get("amount")))
        except ValueError:
            continue
    return floor


def require_increase(item, proposal, *, fresh_cost_age, floors=(), now=None):
    """只增不减：目标必须严格高于现有成本、最新批准与全部历史下限。"""
    observed = item.get("amazonCostSummaryObservedAt")
    if not item.get("amazonCostSummaryEvidence") or not isinstance(observed, str):
        raise ValueError("FRESH_CURRENT_COST_EVIDENCE_REQUIRED")
    if not fresh(observed, fresh_cost_age, now):
        raise ValueError("FRESH_CURRENT_COST_EVIDENCE_REQUIRED")
    summary = item.get("amazonCostSummary") or {}
    currency = item.get("currency")
    if not currency or proposal.get("currency") != currency \
            or summary.get("rmsCostCurrencyCode") != currency:
        raise ValueError("CURRENT_COST_CURRENCY_MISMATCH")
    raw = summary.get("rmsCost")
    price_branch = proposal.get("baselineSource") in PRICE_SOURCES \
        and verified_missing_recommendation(item)
    if raw is None or amount(raw) == 0:
        if item.get("amazonCurrentCostMissingVerified") is not True \
                or not item.get("amazonCostSummaryEvidence"):
            raise ValueError("CURRENT_COST_ABSENCE_UNVERIFIED")
        current = Decimal(0)
    else:
        current = amount(raw)
        if proposal.get("baselineSource") != "ORIGINAL_AMAZON_ESTIMATE" and not price_branch:
            raise ValueError("EXISTING_AMAZON_COST_MUST_TAKE_PRECEDENCE")
        if summary.get("isLowConfidenceAspCost") is not False and not price_branch:
            raise ValueError("EXISTING_AMAZON_COST_REQUIRES_VERIFICATION")
    latest = summary.get("latestCostStatus") or {}
    if latest.get("status") == "APPROVED" and latest.get("rmsCost") is not None:
        if latest.get("currencyCode") and latest.get("currencyCode") != currency:
            raise ValueError("APPROVED_COST_CURRENCY_MISMATCH")
        current = max(current, amount(latest["rmsCost"]))
    current = max(current, floor_amount(floors))
    candidate = amount(proposal.get("candidate"))
    if candidate <= current:
        raise ValueError("CANDIDATE_NOT_HIGHER_THAN_CURRENT_COST")
    return {"currentCost": str(current), "increase": str(candidate - current)}


def checked_candidate(item, proposal, *, fresh_cost_age, floors=(), now=None):
    """在 plan 之上加只增不减检查；不满足时保留原因。"""
    if proposal.get("state") != "PREPARED_NOT_SUBMITTED":
        return proposal
    try:
        guard = require_increase(item, proposal, fresh_cost_age=fresh_cost_age,
                                 floors=floors, now=now)
    except ValueError as exc:
        reason = str(exc)
        return {**proposal, "state": "EXCLUDED_BY_SKILL"
                if reason == "CANDIDATE_NOT_HIGHER_THAN_CURRENT_COST"
                else "NEEDS_AMAZON_COST_VERIFICATION", "reason": reason}
    return {**proposal, **guard}


def currency_precision(marketplace, candidate):
    """日元站只接受整数金额；含非零小数时停下等人决定，不擅自取整。"""
    if str(marketplace) not in JP_MARKETPLACES:
        return True
    try:
        value = Decimal(str(candidate))
    except (InvalidOperation, ValueError):
        return False
    return value == value.to_integral_value()


def verdict(row, item, target):
    """回读判定：身份一致且目标金额以 SELLER 或争议金额到达才算受理。"""
    result = {"fnsku": item.get("fnsku"), "target": str(target),
              "rmsCost": None, "rmsCostProvidedBy": None, "status": None,
              "disputedCost": None, "disputeId": None, "costValueSource": None,
              "lastUpdatedDate": None, "identityVerified": False}
    if not isinstance(row, dict) or not row:
        return {**result, "state": "OUTCOME_UNKNOWN", "reason": "回读没有找到该 FNSKU"}
    target_value = Decimal(str(target))
    identity = (all(row.get(key) == item.get(key) for key in ("fnsku", "asin", "msku"))
                and row.get("rmsCostCurrencyCode") == item.get("currency"))
    disputed = row.get("disputedCost")
    applied = (row.get("rmsCost") is not None
               and _same(row["rmsCost"], target_value)
               and row.get("rmsCostProvidedBy") == "SELLER")
    disputed_at_target = disputed is not None and _same(disputed, target_value)
    status = row.get("status")
    if identity and (applied or disputed_at_target):
        state = "SUBMISSION_ACCEPTED"
    elif identity and status == "DOCUMENT_REQUIRED":
        state = "DOCUMENT_REQUIRED"
    else:
        state = "OUTCOME_UNKNOWN"
    return {**result, "state": state, "identityVerified": identity,
            "rmsCost": row.get("rmsCost"), "rmsCostProvidedBy": row.get("rmsCostProvidedBy"),
            "status": status, "disputedCost": disputed, "disputeId": row.get("disputeId"),
            "costValueSource": row.get("costValueSource"),
            "lastUpdatedDate": row.get("lastUpdatedDate"),
            "reason": "" if state != "OUTCOME_UNKNOWN" else "回读未确认来源、状态与金额同时一致"}


def _same(value, target):
    try:
        return Decimal(str(value)) == target
    except (InvalidOperation, TypeError, ValueError):
        return False
