"""FBA 员工迁移验收：pull 每账号 1 条；run 的成功 / 失败 / 需人工路径。

只使用 Ctx.for_test 和内存 SQLite，不连真实外部服务，不写仓库里的 data/。
"""
import asyncio
import io
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from openpyxl import Workbook

from agent_platform.database.store import Store
from agent_platform.employees.fba import audit as audit_module
from agent_platform.employees.fba import page, pull, run as run_module
from agent_platform.employees.fba import price as price_module
from agent_platform.employees.fba import submit as submit_module
from agent_platform.framework.ctx import Ctx
from agent_platform.framework.results import Failed, Item, NeedsReview, Succeeded

TIMING = {
    "fba_current_cost_max_age_seconds": 600,
    "fba_cost_source_max_age_seconds": 86400,
    "fba_report_download_seconds": 120,
    "fba_readback_wait_seconds": 0,
    "integration_timeout_seconds": 30,
    "erp_timeout_seconds": 30,
}


async def _no_sleep(_seconds):
    return None


@pytest.fixture
def store():
    instance = Store(":memory:")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def workdir():
    """测试用工作目录：放在仓库根目录的 .tmp-fba-tests（.gitignore 已忽略），避开系统临时目录的沙箱限制。"""
    path = Path(__file__).resolve().parents[3] / ".tmp-fba-tests"
    path.mkdir(parents=True, exist_ok=True)
    return path


def services(store):
    return SimpleNamespace(
        store=store,
        connections=SimpleNamespace(browser=None),
        timing=SimpleNamespace(read=lambda: dict(TIMING)),
        integrations=SimpleNamespace(read=lambda provider: {
            "transport": "api", "base_url": "https://openapi.lingxing.com",
            "app_id": "", "app_secret": "", "mcp_url": "", "mcp_key": ""}),
    )


class FakePage:
    """按 page.py 的脚本内容返回页面数据；同时记录调用，便于断言没有上传。"""

    def __init__(self, row, readback_row):
        self.row = row
        self.readback_row = readback_row
        self.calls = []
        self.catalog = {"origin": "https://sellercentral.amazon.com", "current": "M1",
                        "selected": ["M1"],
                        "marketplaces": [{"id": "M1", "label": "US", "merchants": ["M1"]}]}

    async def __call__(self, name, **params):
        self.calls.append((name, params))
        if name == "browser.read":
            return {"url": "https://sellercentral.amazon.com/inventory-reimbursement/cost-management"}
        if name == "browser.home":
            return "https://sellercentral.amazon.com/"
        if name == "browser.goto":
            return {"url": params["url"]}
        if name != "browser.evaluate":
            raise AssertionError(f"unexpected tool: {name}")
        expression = params["expression"]
        if "fnskuReportForBulkUpdate" in expression:
            return json.dumps({"readyToDownload": True,
                               "location": "https://example.invalid/report.xlsx"})
        if "const wanted" in expression:
            found = {} if self.readback_row is None else {
                self.readback_row["fnsku"]: self.readback_row}
            return json.dumps({"found": found, "receipts": {},
                               "observedAt": "2026-11-19T00:00:00+00:00",
                               "truncatedSources": [], "scannedItems": 1})
        if "inventoryCostSummary" in expression and "pageNumber" in expression:
            return json.dumps({"items": [self.row]})
        if "getPresignedS3UrlForBulkUpdate" in expression:
            return json.dumps({"putStatus": 200, "bytes": 1000})
        if "window.__fbaUpload=window.__fbaUpload" in expression:
            return json.dumps({"ready": True})
        if "TRANSFER_OFFSET_MISMATCH" in expression:
            return json.dumps({"received": 1})
        if "UNIQUE_LIVE_MERCHANT_REQUIRED" in expression:
            return json.dumps({"marketplaceNumericId": "M1", "merchants": ["M1"]})
        if "SELECT_HEADER_MISSING" in expression:
            return json.dumps({"changed": True, "expected": "M1", "value": "M1",
                               "signin": False, "otp": False})
        if "marketplaceMerchants" in expression and "marketplaces" in expression:
            return json.dumps(self.catalog)
        raise AssertionError(f"unexpected script: {expression[:120]}")


class FakeErp:
    def __init__(self, content):
        self.content = content
        self.downloads = []

    def download(self, url, timeout=None):
        self.downloads.append((url, timeout))
        return {"status": 200, "body": self.content}


class FakeSpErp:
    """SP-API 回退路径：目录 + 透传响应都从内存返回。"""

    def api(self, method, path):
        return {"body": {"data": [{"sid": -4, "amazonSellerId": "M1",
                                   "marketplaceId": "ATVPDKIKX0DER",
                                   "currencyCode": "USD"}]}}

    def request(self, **fields):
        return {"status": 200, "body": {
            "sku": "SKU-1",
            "summaries": [{"marketplaceId": "ATVPDKIKX0DER", "asin": "A1", "fnSku": "F1",
                           "lastUpdatedDate": "2026-10-01T00:00:00Z"}],
            "attributes": {"purchasable_offer": [{
                "marketplace_id": "ATVPDKIKX0DER", "audience": "ALL", "currency": "USD",
                "our_price": [{"schedule": [{"value_with_tax": 20.1}]}]}]}}}


def template_bytes():
    book = Workbook()
    sheet = book.active
    sheet.title = "Part_1"
    sheet.append(["FNSKU", "ASIN", "貨幣", "最新核准成本來源", "Amazon 預估成本",
                  "最新核准成本", "賣家新成本", "上次更新成本的日期"])
    sheet.append(["F1", "A1", "USD", "AMAZON", 10, 9, None, "2026-10-01"])
    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()


def cost_row():
    return {"rmsCost": 10, "rmsCostProvidedBy": "AMAZON", "isLowConfidenceAspCost": False,
            "rmsCostCurrencyCode": "USD", "msku": "SKU-1", "asin": "A1", "fnsku": "F1",
            "latestCostStatus": {"status": "NO_UPDATE_REQUESTED"}}


def readback_row(cost):
    return {"fnsku": "F1", "asin": "A1", "msku": "SKU-1", "rmsCost": cost,
            "rmsCostProvidedBy": "SELLER", "rmsCostCurrencyCode": "USD",
            "status": "NO_UPDATE_REQUESTED", "disputedCost": None, "disputeId": None,
            "costValueSource": "SELLER", "lastUpdatedDate": "2026-10-02"}


def make_ctx(store, fake):
    ctx = Ctx.for_test(sleep=_no_sleep, tool=fake, services=services(store), shop_id="1050")
    ctx.item = Item(business_key="audit:B1:2026-11-19", sid="10", payload={"kind": "audit"})
    return ctx


def test_pull_one_item_per_amazon_account(store):
    for shop_id, platform, expired in (("B1", "亚马逊-美国", 0), ("B2", "亚马逊-英国", 0),
                                       ("W1", "沃尔玛-全球", 0), ("B3", "亚马逊-美国", 1)):
        store.insert("store_info", {"shop_id": shop_id, "name": shop_id, "platform": platform,
                                    "account": "", "expired": expired, "oauth": "", "seen_at": 0})
    for sid, browser_id in (("12", "B1"), ("10", "B1"), ("20", "B2"), ("-900001", "W1"),
                            ("30", "B3")):
        store.execute("INSERT INTO store_binding (sid,brand,browser_id,account_name,updated_at) "
                      "VALUES (?,?,?,?,?)", (sid, "", browser_id, "", 0))
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store))
    items = asyncio.run(pull.pull(ctx))
    assert len(items) == 2
    by_account = {item.business_key.split(":")[1]: item for item in items}
    assert by_account["B1"].sid == "10"
    assert by_account["B2"].sid == "20"
    assert all(item.payload == {"kind": "audit"} for item in items)
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    assert by_account["B1"].business_key == f"audit:B1:{day}"


def test_run_submits_and_reads_back(store, monkeypatch, workdir):
    monkeypatch.setattr(submit_module, "allow_submit", lambda: True)
    monkeypatch.setattr(submit_module, "EVIDENCE", workdir / "fba")
    erp = FakeErp(template_bytes())
    monkeypatch.setattr(run_module, "_client", lambda ctx: erp)
    fake = FakePage(cost_row(), readback_row("13.00"))
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, Succeeded), getattr(result, "reason", result)
    assert "提交 1 条" in result.evidence
    assert ctx.submitted is True
    assert store.one("SELECT state FROM fba_cost_attempt")["state"] == "VERIFIED"
    assert erp.downloads and erp.downloads[0][0] == "https://example.invalid/report.xlsx"


def test_run_allow_submit_false_generates_excel_without_upload(store, monkeypatch, workdir):
    monkeypatch.setattr(submit_module, "allow_submit", lambda: False)
    monkeypatch.setattr(submit_module, "EVIDENCE", workdir / "fba")
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(template_bytes()))
    fake = FakePage(cost_row(), readback_row("13.00"))
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, NeedsReview), getattr(result, "reason", result)
    assert "allow_submit=false" in result.reason and "prepared.xlsx" in result.reason
    assert ctx.submitted is False
    assert store.one("SELECT count(*) AS n FROM fba_cost_attempt")["n"] == 0
    assert not any("getPresignedS3UrlForBulkUpdate" in params.get("expression", "")
                   for name, params in fake.calls if name == "browser.evaluate")


def test_run_readback_mismatch_is_needs_review(store, monkeypatch, workdir):
    monkeypatch.setattr(submit_module, "allow_submit", lambda: True)
    monkeypatch.setattr(submit_module, "EVIDENCE", workdir / "fba")
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(template_bytes()))
    fake = FakePage(cost_row(), readback_row("12.00"))
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, NeedsReview), getattr(result, "reason", result)
    assert "回读未确认" in result.reason


def test_run_all_prices_missing_is_failed(store, monkeypatch):
    async def no_price(ctx, erp, merchant, site, items):
        return {item["fnsku"]: (None, "领星：没有唯一 Listing；SP-API：没有常规售价")
                for item in items}

    monkeypatch.setattr(audit_module.price, "lookup_many", no_price)
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(b""))
    row = cost_row()
    row["isLowConfidenceAspCost"] = True
    fake = FakePage(row, None)
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, Failed), getattr(result, "reason", result)
    assert "价格来源" in result.reason


def test_sp_api_lookup_returns_listing(store):
    item = {"merchant": "amzn1.merchant.o.M1", "marketplace": "ATVPDKIKX0DER",
            "msku": "SKU-1", "asin": "A1", "fnsku": "F1", "currency": "USD"}
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    listing, reason = asyncio.run(
        price_module._sp_api(ctx, FakeSpErp(), item["merchant"], "US", item))
    assert reason == ""
    assert listing["source"] == "SP_API_LISTING_PRICE"
    assert listing["price"] == "20.1"
