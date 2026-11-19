"""FBA 成本规则与台账自检：公式、只增不减、历史下限、日元精度、回读判定与工作簿校验。"""
import asyncio
import os
import sys
import tempfile
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMP_ROOT = os.path.join(ROOT, ".tmp-fba-rules")
sys.path.insert(0, os.path.join(ROOT, "backend"))

from agent_platform.database.store import Store  # noqa: E402
from agent_platform.connectors.lingxing import generate_sign  # noqa: E402
from agent_platform.employees.fba import price, repository, rules, workbook  # noqa: E402
from agent_platform.settings.timing import DEFAULTS, RANGES, TimingSettings  # noqa: E402


def test_lingxing():
    signature = generate_sign(
        {"sid": "123", "search_field": "seller_sku", "search_value": ["SKU-1", "SKU-2"],
         "exact_search": 1, "is_delete": 0, "offset": 0, "length": 1000},
        "tok", "0123456789abcdef0123456789abcdef", 1700000000)
    check(signature == "aeR5dJqRb/s1WpKdTGfuJ6+/PICIW1fngox9ysWuq1GKo2JB/ejfBU3DJcbGlbie",
          "领星签名与旧实现一致")
    sellers = {"code": 0, "data": [{"seller_id": "M1", "marketplace_id": 1, "sid": 839}]}
    response = {"code": 0, "total": 1, "data": [{
        "sid": 839, "seller_sku": "SKU-1", "marketplace": "US", "currency_code": "USD",
        "is_delete": 0, "price": "20.10", "asin": "A1", "fnsku": "F1",
        "update_time": "2026-11-01"}]}
    item = {"merchant": "amzn1.merchant.o.M1", "marketplace": "1", "msku": "SKU-1",
            "asin": "A1", "fnsku": "F1", "currency": "USD"}
    listing, reason = price.lingxing_candidate(item, sellers, response)
    check(listing is not None and reason == "" and
          listing["price"] == "20.10" and listing["source"] == "LINGXING_LISTING_PRICE",
          "领星 Listing 校验通过")
    wrong = dict(response["data"][0], currency_code="EUR")
    check(price.lingxing_candidate(item, sellers, {"code": 0, "total": 1, "data": [wrong]})[0]
          is None, "领星币种不一致拒绝")
    deleted = dict(response["data"][0], is_delete=1)
    check(price.lingxing_candidate(item, sellers, {"code": 0, "total": 1, "data": [deleted]})[0]
          is None, "领星已删除 Listing 拒绝")
    check(price.lingxing_candidate(item, sellers, {"code": 0, "total": 2, "data": [response["data"][0]]})[0]
          is None, "领星总数不一致拒绝")
    missing = price.lingxing_candidate(
        dict(item, merchant="amzn1.merchant.o.OTHER"), sellers, response)
    check(missing[0] is None and "唯一店铺" in missing[1], "领星店铺不唯一/不存在拒绝")
    proposal = rules.plan({**item, "amazonCostSummary": {
        "rmsCost": 10.0, "rmsCostProvidedBy": "AMAZON", "rmsCostCurrencyCode": "USD",
        "asin": "A1", "fnsku": "F1", "isLowConfidenceAspCost": True,
        "latestCostStatus": {"status": "NO_UPDATE_REQUESTED", "disputedCost": None}},
        "amazonCostSummaryEvidence": "https://example/evidence",
        "amazonCostSummaryObservedAt": now(),
        "amazonRecommendationMissingVerified": True, "listingPrice": listing},
        max_source_age=86400)
    check(proposal["state"] == "PREPARED_NOT_SUBMITTED" and
          proposal["baselineSource"] == "LINGXING_LISTING_PRICE" and
          proposal["candidate"] == "7.04", "领星售价分支参与公式")

    mcp_item = {"merchant": "amzn1.merchant.o.M1", "marketplace": "1", "msku": "SKU-1",
                "asin": "A1", "fnsku": "F1", "currency": "USD"}
    from agent_platform.connectors.lingxing_mcp import LingxingMcpClient
    client = LingxingMcpClient("https://example.invalid/mcp", "key")
    client.call = lambda tool_id, params: (
        {"code": 1, "success": True, "data": {"list": [
            {"id": 376, "seller_id": "M1", "country_code": "US", "is_concept": 0,
             "name": "US"}]}}
        if tool_id == "get_my_sids" else
        {"code": 1, "success": True, "data": {"data": {"total": 1, "list": [
            {"store_id": 376, "msku": "SKU-1", "asin": "A1", "fnsku": "F1",
             "price": "20.10", "regular_price_currency_code": "USD", "is_delete": "0",
             "marketplace_id": "ATVPDKIKX0DER"}]}}})
    mcp_sellers = client.sellers()
    mcp_listing, mcp_reason = price.lingxing_candidate(
        mcp_item, mcp_sellers, client.listings(376, ["SKU-1"]), site="US")
    check(mcp_listing is not None and mcp_reason == "" and
          mcp_listing["price"] == "20.10", "MCP 店铺与 Listing 校验通过")
    other = {"merchant": "amzn1.merchant.o.M1", "marketplace": "2", "msku": "SKU-1",
             "asin": "A1", "fnsku": "F1", "currency": "USD"}
    check(price.lingxing_candidate(other, mcp_sellers, client.listings(376, ["SKU-1"]),
                                   site="CA")[0] is None, "MCP 站点不匹配拒绝")


def test_lookup_many():
    from types import SimpleNamespace

    sellers = {"code": 0, "data": [{"seller_id": "M1", "marketplace_id": 1, "sid": 839}]}
    response = {"code": 0, "total": 2, "data": [
        {"sid": 839, "seller_sku": "SKU-1", "marketplace": "US", "currency_code": "USD",
         "is_delete": 0, "price": "20.10", "asin": "A1", "fnsku": "F1"},
        {"sid": 839, "seller_sku": "SKU-2", "marketplace": "US", "currency_code": "USD",
         "is_delete": 0, "price": "30.00", "asin": "A2", "fnsku": "F2"}]}

    class FakeClient:
        def sellers(self):
            return sellers

        def listings(self, sid, skus):
            return response

    class FakeCtx:
        services = SimpleNamespace(
            integrations=SimpleNamespace(read=lambda provider: {"transport": "api"}),
            timing=SimpleNamespace(read=lambda: {"integration_timeout_seconds": 30}))

        async def call(self, fn, *args, readonly, **kw):
            return await fn(*args, **kw)

    items = [{"merchant": "amzn1.merchant.o.M1", "marketplace": "1", "msku": "SKU-1",
              "asin": "A1", "fnsku": "F1", "currency": "USD"},
             {"merchant": "amzn1.merchant.o.M1", "marketplace": "1", "msku": "SKU-2",
              "asin": "A2", "fnsku": "F2", "currency": "USD"}]
    original = price._lingxing_client
    try:
        price._lingxing_client = lambda services: FakeClient()
        results = asyncio.run(price.lookup_many(FakeCtx(), None, "M1", "US", items))
        check(results["F1"][0]["source"] == "LINGXING_LISTING_PRICE" and
              results["F2"][0]["price"] == "30.00", "批量补价走领星")
        price._lingxing_client = lambda services: (_ for _ in ()).throw(
            ValueError("未配置"))
        original_sp = price._sp_api

        async def fake_sp(*args, **kwargs):
            return ({"price": "9.99", "currency": "USD", "observedAt": now(),
                     "source": "SP_API_LISTING_PRICE"}, "")
        price._sp_api = fake_sp
        try:
            results = asyncio.run(price.lookup_many(FakeCtx(), None, "M1", "US", items))
            check(all(row[0]["source"] == "SP_API_LISTING_PRICE" for row in results.values()),
                  "领星未配置时回退 SP-API")
        finally:
            price._sp_api = original_sp
    finally:
        price._lingxing_client = original


def check(condition, label):
    if not condition:
        raise AssertionError(label)
    print("ok:", label)


def now():
    return datetime.now(timezone.utc).isoformat()


def item(current=16.15, recommendation=16.15, low_confidence=False, currency="CAD"):
    summary = {"rmsCost": current, "rmsCostProvidedBy": "AMAZON",
               "rmsCostCurrencyCode": currency, "asin": "A1", "fnsku": "F1",
               "msku": "S1", "isLowConfidenceAspCost": low_confidence,
               "latestCostStatus": {"status": "NO_UPDATE_REQUESTED",
                                    "disputedCost": None, "disputeId": None}}
    return {"merchant": "M1", "marketplace": "A2EUQ1WTGCTBG2", "msku": "S1",
            "asin": "A1", "fnsku": "F1", "currency": currency,
            "amazonCostSummary": summary, "amazonCostSummaryEvidence": "https://example/evidence",
            "amazonCostSummaryObservedAt": now(), "amazonRecommendation": recommendation}


def test_rules():
    base = item()
    plan = rules.plan(base, max_source_age=86400)
    check(plan["state"] == "PREPARED_NOT_SUBMITTED", "推荐分支可提交")
    check(plan["candidate"] == "21.00", "16.15 × 1.3 = 21.00（HALF_UP）")
    checked = rules.checked_candidate(base, plan, fresh_cost_age=600)
    check(checked["state"] == "PREPARED_NOT_SUBMITTED", "只增不减通过")
    check(Decimal(checked["currentCost"]) == Decimal("16.15"), "当前成本识别")

    higher = rules.checked_candidate(base, plan, fresh_cost_age=600,
                                     floors=[{"amount": "21.00"}])
    check(higher["state"] == "EXCLUDED_BY_SKILL" and
          higher["reason"] == "CANDIDATE_NOT_HIGHER_THAN_CURRENT_COST", "历史下限拦截 21.00")

    stale = dict(base, amazonCostSummaryObservedAt="2020-01-01T00:00:00+00:00")
    check(rules.plan(stale, max_source_age=86400)["state"] == "SOURCE_STALE", "来源过期")
    check(rules.checked_candidate(
        stale, rules.plan(stale, max_source_age=86400), fresh_cost_age=600)["state"]
        != "PREPARED_NOT_SUBMITTED", "过期证据不能通过只增不减")

    missing = item(current=10.0, recommendation=None, low_confidence=True)
    missing["amazonRecommendationMissingVerified"] = True
    missing["listingPrice"] = {"price": "20.10", "currency": "CAD", "observedAt": now()}
    proposal = rules.plan(missing, max_source_age=86400)
    check(proposal["state"] == "PREPARED_NOT_SUBMITTED", "缺推荐走售价分支")
    check(proposal["candidate"] == "7.04" and
          proposal["baselineSource"] == "SP_API_LISTING_PRICE", "20.10 × 0.35 = 7.04")
    check(rules.checked_candidate(missing, proposal, fresh_cost_age=600)["state"]
          == "EXCLUDED_BY_SKILL", "售价 35% 低于现有成本时拦截")

    unverified = item(current=10.0, recommendation=None, low_confidence=False)
    unverified["listingPrice"] = {"price": "20.10", "currency": "CAD", "observedAt": now()}
    check(rules.plan(unverified, max_source_age=86400)["state"] == "PREPARED_NOT_SUBMITTED"
          and rules.plan(unverified, max_source_age=86400)["baselineSource"]
          == "ORIGINAL_AMAZON_ESTIMATE", "有成本时仍走 Amazon 推荐")

    check(rules.currency_precision("A1VC38T7YXB528", "1408.50") is False, "日元非整数目标拦截")
    check(rules.currency_precision("A1VC38T7YXB528", "1409.00") is True, "日元整数目标通过")
    check(rules.currency_precision("ATVPDKIKX0DER", "13.50") is True, "非日元站点不限制")

    row = {"fnsku": "F1", "asin": "A1", "msku": "S1", "rmsCost": "13.00",
           "rmsCostProvidedBy": "SELLER", "rmsCostCurrencyCode": "CAD",
           "status": "APPROVED", "disputedCost": None, "disputeId": None,
           "costValueSource": "SELLER", "lastUpdatedDate": "2026-11-16"}
    verdict = rules.verdict(row, item(current=10.0, recommendation=10.0), "13.00")
    check(verdict["state"] == "SUBMISSION_ACCEPTED", "SELLER + 目标金额算受理")
    disputed = rules.verdict(dict(row, rmsCost="10.00", rmsCostProvidedBy="AMAZON",
                                  disputedCost="13.00"), item(current=10.0, recommendation=10.0),
                             "13.00")
    check(disputed["state"] == "SUBMISSION_ACCEPTED", "争议金额等于目标算受理")
    check(rules.verdict(None, item(), "13.00")["state"] == "OUTCOME_UNKNOWN", "找不到行算未知")
    document = rules.verdict(dict(row, status="DOCUMENT_REQUIRED", rmsCost="10.00",
                                  rmsCostProvidedBy="AMAZON"),
                             item(current=10.0, recommendation=10.0), "13.00")
    check(document["state"] == "DOCUMENT_REQUIRED", "需证明文件单独记")


def test_schema():
    os.makedirs(TEMP_ROOT, exist_ok=True)
    handle, path = tempfile.mkstemp(dir=TEMP_ROOT, suffix=".sqlite3")
    os.close(handle)
    store = Store(path)
    try:
        tables = {row["name"] for row in store.all(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        check("fba_cost_candidate" in tables and "fba_cost_observation" in tables,
              "候选与观察表已建")
        columns = {row["name"] for row in store.all("PRAGMA table_info(fba_cost_attempt)")}
        check({"sid", "msku"} <= columns, "尝试表带 sid 与 msku")
        candidate = {"business_key": "K1", "merchant": "M1", "marketplace": "A1",
                     "fnsku": "F1", "asin": "A1", "msku": "S1", "currency": "USD",
                     "before_cost": "10.00", "baseline": "10.00", "candidate": "13.00",
                     "baseline_source": "ORIGINAL_AMAZON_ESTIMATE", "state": "PREPARED_NOT_SUBMITTED",
                     "reason": "", "policy_version": "p", "observed_at": now()}
        check(repository.upsert_candidate(store, candidate) is True, "候选写入")
        check(repository.upsert_candidate(store, candidate) is False, "候选重复只更新")
        check(repository.prepared(store, 10)[0]["fnsku"] == "F1", "可提交候选可查")
        repository.add_observation(store, {
            "business_key": "K1", "merchant": "M1", "marketplace": "A1", "fnsku": "F1",
            "currency": "USD", "kind": "AMAZON", "amount": "10.00",
            "evidence": "e", "observed_at": now()})
        repository.add_observation(store, {
            "business_key": "K1", "merchant": "M1", "marketplace": "A1", "fnsku": "F1",
            "currency": "USD", "kind": "AMAZON", "amount": "10.00",
            "evidence": "e2", "observed_at": now()})
        check(len(repository.floors(store, "K1")) == 1, "同键同金额只记一条下限")
        timing = TimingSettings(store).read()
        check(timing["fba_current_cost_max_age_seconds"] == 600 and
              timing["fba_cost_source_max_age_seconds"] == 86400, "FBA 时效配置可读")
        check("fba_current_cost_max_age_seconds" in DEFAULTS and
              "fba_cost_source_max_age_seconds" in RANGES, "时效配置已登记")
        from agent_platform.settings.integrations import IntegrationSettings
        integrations = IntegrationSettings(store)
        public = integrations.save("lingxing", {
            "transport": "mcp", "mcp_url": "https://example.invalid/mcp",
            "mcp_key": "secret-key"})
        check(public["mcp_key_set"] is True and public["mcp_mode"] == "http",
              "领星 MCP 配置可保存")
        values = integrations.read("lingxing")
        check(values["mcp_key"] == "secret-key" and
              values["mcp_url"] == "https://example.invalid/mcp", "领星 MCP Key 加密存取")
    finally:
        store.close()


def test_workbook():
    from openpyxl import Workbook, load_workbook
    folder = os.path.join(TEMP_ROOT, "workbook")
    os.makedirs(folder, exist_ok=True)
    original = os.path.join(folder, "original.xlsx")
    prepared = os.path.join(folder, "prepared.xlsx")
    book = Workbook()
    sheet = book.active
    sheet.title = "Part_1"
    sheet.append(["ASIN", "Fnsku", "亚马逊预估的成本", "最新批准的成本",
                  "最新批准成本的来源", "货币", "上次更新成本的日期", "卖家新成本"])
    sheet.append(["A1", "F1", 10.0, "-", "AMAZON", "USD", "2026-01-01", None])
    sheet.append(["A2", "F2", 5.0, 4.5, "AMAZON", "USD", "2026-01-02", None])
    book.save(original)
    before = open(original, "rb").read()
    written = workbook.prepare(original, prepared, [
        {"fnsku": "F1", "asin": "A1", "currency": "USD", "target": "13.00"}])
    check(written["floors"][0]["kind"] == "TEMPLATE_AMAZON", "模板 Amazon 预估进入下限")
    check(open(original, "rb").read() == before, "原件字节不变")
    values = workbook.readback(prepared)
    check(Decimal(str(values["F1"]["new_cost"])) == Decimal("13.00"), "目标格已写入")
    check(values["F2"]["new_cost"] == "", "非目标行未改写")
    check(load_workbook(prepared, data_only=False).sheetnames == ["Part_1"], "工作表保留")
    try:
        workbook.prepare(original, os.path.join(folder, "low.xlsx"), [
            {"fnsku": "F1", "asin": "A1", "currency": "USD", "target": "9.00"}])
        raise AssertionError("低于模板金额必须拒绝")
    except ValueError as exc:
        check("TARGET_MUST_INCREASE_TEMPLATE_COST" in str(exc), "低于模板金额拒绝")
    try:
        workbook.prepare(original, os.path.join(folder, "jp.xlsx"), [
            {"fnsku": "F1", "asin": "A1", "currency": "USD", "target": "13.50"}],
            marketplace="A1VC38T7YXB528")
        raise AssertionError("日元小数必须拒绝")
    except ValueError as exc:
        check("CURRENCY_PRECISION_CHOICE_REQUIRED" in str(exc), "日元小数拒绝")
    import shutil
    shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    test_rules()
    test_lingxing()
    test_lookup_many()
    test_schema()
    test_workbook()
    print("FBA 规则自检通过")
