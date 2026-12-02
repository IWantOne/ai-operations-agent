"""FBA 员工迁移验收：pull 每账号 1 条；run 的成功 / 失败 / 需人工路径。

只使用 Ctx.for_test 和内存 SQLite，不连真实外部服务，不写仓库里的 data/。
"""
import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook

from agent_platform.connectors.cdp import (CDPNetworkError, CDPPortUnavailable,
                                           CDPSessionUnavailable, CDPTimeout)
from agent_platform.connectors.effiseller import ErpError
from agent_platform.connectors.lingxing import LingxingError
from agent_platform.database.store import Store
from agent_platform.employees.fba import audit as audit_module
from agent_platform.employees.fba import browser as browser_module
from agent_platform.employees.fba import page, pull, repository, run as run_module
from agent_platform.employees.fba import price as price_module
from agent_platform.employees.fba import readback as readback_module
from agent_platform.employees.fba import submit as submit_module
from agent_platform.employees.fba import workbook as workbook_module
from agent_platform.framework.ctx import Ctx
from agent_platform.framework.queue import DetailQueue
from agent_platform.framework.results import (Failed, Item, NeedsReview, Succeeded, Transient,
                                              WindowNotReady)
from agent_platform.tools import sellercentral as market
from agent_platform.tools import sellercentral_login as login

TIMING = {
    "fba_current_cost_max_age_seconds": 600,
    "fba_cost_source_max_age_seconds": 86400,
    "fba_report_download_seconds": 120,
    "fba_readback_wait_seconds": 0,
    "integration_timeout_seconds": 30,
    "lingxing_max_concurrency": 1,
    "lingxing_min_interval_seconds": 0,
    "erp_timeout_seconds": 30,
    "login_wait_seconds": 1,
}


@pytest.fixture(autouse=True)
def _seller_page_opened(monkeypatch):
    """员工用例只验业务流转；open_seller_page 的 goto/pass_auth 由 tools 单测覆盖。"""
    async def opened(ctx, origin, path, marketplace_id, timeout):
        return origin + path
    monkeypatch.setattr(login, "open_seller_page", opened)


async def _no_sleep(_seconds):
    return None


async def _no_pull(_ctx):
    return []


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
        self.rows = None
        self.calls = []
        self.login_error = None
        self.network_error = None
        self.report_ready = True
        # 页面下拉框默认拿不到：新逻辑必须在没有 current/selected 时也能读成本。
        self.catalog = {"origin": "https://sellercentral.amazon.com", "current": "",
                        "selected": [],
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
        if "COST_PAGE_HEALTH" in expression:
            return json.dumps({"origin": "https://sellercentral.amazon.com",
                               "href": "https://sellercentral.amazon.com/"
                                       "inventory-reimbursement/cost-management"})
        if self.login_error and "marketplaceMerchants" in expression:
            # 真实链路里 CDP 已按异常文本把登录失效转成 CDPSessionUnavailable。
            raise CDPSessionUnavailable(f"页面脚本出错：Error: {self.login_error}")
        if self.network_error == "report" and "fnskuReportForBulkUpdate" in expression:
            raise CDPNetworkError(
                "页面脚本出错：Error: NETWORK:https://sellercentral.amazon.com/"
                "inventory-reimbursement/api/v1/cost-management/fnskuReportForBulkUpdate"
                ":Failed to fetch")
        if self.network_error == "upload" and "getPresignedS3UrlForBulkUpdate" in expression:
            raise CDPNetworkError(
                "页面脚本出错：Error: NETWORK:https://sellercentral.amazon.com/"
                "inventory-reimbursement/api/v1/cost-management/"
                "getPresignedS3UrlForBulkUpdate:Failed to fetch")
        if "fnskuReportForBulkUpdate" in expression:
            assert "fbaToken(20000)" in expression, "REPORT 必须先等待 CSRF token"
            return json.dumps({"readyToDownload": self.report_ready,
                               "location": "https://example.invalid/report.xlsx"})
        if "const wanted" in expression:
            found = {} if self.readback_row is None else {
                self.readback_row["fnsku"]: self.readback_row}
            return json.dumps({"found": found, "receipts": {},
                               "observedAt": "2026-11-19T00:00:00+00:00",
                               "truncatedSources": [], "scannedItems": 1})
        if "inventoryCostSummary" in expression and "pageNumber" in expression:
            return json.dumps({"items": self.rows if self.rows is not None else [self.row]})
        if "getPresignedS3UrlForBulkUpdate" in expression:
            assert "fbaToken(20000)" in expression, "UPLOAD 必须先等待 CSRF token"
            return json.dumps({"putStatus": 200, "bytes": 1000})
        if "window.__fbaUpload=window.__fbaUpload" in expression:
            return json.dumps({"ready": True})
        if "TRANSFER_OFFSET_MISMATCH" in expression:
            return json.dumps({"received": 1})
        if "MARKET_NOT_IN_CATALOG" in expression:
            return json.dumps({"marketplaceNumericId": "M1", "merchants": ["M1"]})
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


def template_bytes(headers=None):
    book = Workbook()
    sheet = book.active
    sheet.title = "Part_1"
    sheet.append(headers or ["FNSKU", "ASIN", "貨幣", "最新核准成本來源", "Amazon 預估成本",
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


def test_workbook_accepts_english_headers_case_insensitive_and_keeps_them(workdir):
    """官方报告表头是英文且大小写混合；匹配要忽略大小写，写回后表头原样保留。"""
    headers = ["fnsku", "asin", "currency", "Source of Latest Approved Cost",
               "AMAZON ESTIMATED COST", "latest approved cost", "seller new cost",
               "Date of Last Updated Cost"]
    original = workdir / "english.xlsx"
    original.write_bytes(template_bytes(headers))
    prepared = workdir / "english-prepared.xlsx"

    result = workbook_module.prepare(original, prepared, [{
        "fnsku": "F1", "asin": "A1", "currency": "USD", "target": "13.00"}])

    assert result["changes"][0]["newValue"] == "13.00"
    book = load_workbook(prepared)
    try:
        assert [cell.value for cell in book["Part_1"][1]] == headers
        assert book["Part_1"]["G2"].value == 13
    finally:
        book.close()


def make_ctx(store, fake):
    ctx = Ctx.for_test(sleep=_no_sleep, tool=fake, services=services(store), shop_id="1050")
    ctx.item = Item(business_key="audit:B1:ATVPDKIKX0DER", sid="10",
                    payload={"kind": "audit", "account": "B1",
                             "marketplace": "ATVPDKIKX0DER", "audit_day": repository.today()})
    return ctx


@pytest.fixture(autouse=True)
def logged_in_entry(monkeypatch):
    """默认把标准入口当成已登录、已在目标站点；用例要测入口本身时自行改这两个桩。"""
    state = {"gate": "LOGGED_IN", "host": "sellercentral.amazon.com", "countryText": "美国"}

    async def prepare(_ctx, marketplace_id, timeout=None):
        assert marketplace_id in market.MARKET_CODES
        return "https://sellercentral.amazon.com"

    monkeypatch.setattr(login, "enter_store", prepare)
    return state


def bind_store(store, sid, browser_id, negative=None, marketplace_id="", marketplace=""):
    """建一条绑定；给了负数店号就同时建 sid_link 与智易飞店铺目录行。"""
    store.execute("INSERT INTO store_binding (sid,brand,browser_id,account_name,updated_at) "
                  "VALUES (?,?,?,?,?)", (sid, "", browser_id, "", 0))
    if negative is None:
        return
    store.execute("INSERT INTO sid_link (positive_sid,negative_sid,store_name,country,updated_at) "
                  "VALUES (?,?,?,?,?)", (sid, negative, "", marketplace, 0))
    store.execute("INSERT INTO amazon_store (store_id,sid,account_id,seller_name,"
                  "amazon_seller_id,marketplace_id,marketplace,currency_code,region,platform,"
                  "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (negative, negative, "", negative, "", marketplace_id, marketplace,
                   "", "", "AMAZON", 0))


def test_pull_one_item_per_account_marketplace(store):
    """同一账号 4 个站点 → 4 条明细，站点各不相同，business_key 含站点。"""
    store.insert("store_info", {"shop_id": "B1", "name": "B1", "platform": "亚马逊-美国",
                                "account": "", "expired": 0, "oauth": "", "seen_at": 0})
    bound = {
        "10": ("-9001", "ATVPDKIKX0DER", "美国"),
        "11": ("-9002", "A2EUQ1WTGCTBG2", "加拿大"),
        "12": ("-9003", "A1AM78C64UM0Y8", "墨西哥"),
        "13": ("-9004", "A2Q3Y263D00KWC", "巴西"),
    }
    for sid, (negative, marketplace_id, marketplace) in bound.items():
        bind_store(store, sid, "B1", negative=negative,
                   marketplace_id=marketplace_id, marketplace=marketplace)
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store))
    items = asyncio.run(pull.pull(ctx))
    assert len(items) == 4
    assert {item.payload["marketplace"] for item in items} == {
        value[1] for value in bound.values()}
    assert len({item.business_key for item in items}) == 4
    day = repository.today()
    by_market = {item.payload["marketplace"]: item for item in items}
    for sid, (_negative, marketplace_id, _marketplace) in bound.items():
        assert by_market[marketplace_id].sid == sid
        assert by_market[marketplace_id].business_key == f"audit:B1:{marketplace_id}"
        assert by_market[marketplace_id].payload == {
            "kind": "audit", "account": "B1", "marketplace": marketplace_id, "audit_day": day}


def test_pull_same_marketplace_multiple_sids_one_item(store):
    """同一账号同一站点绑定多条 sid 时只生成 1 条明细，sid 取最小正数。"""
    store.insert("store_info", {"shop_id": "B1", "name": "B1", "platform": "亚马逊-美国",
                                "account": "", "expired": 0, "oauth": "", "seen_at": 0})
    bind_store(store, "20", "B1", negative="-9101", marketplace_id="ATVPDKIKX0DER",
               marketplace="美国")
    bind_store(store, "21", "B1", negative="-9102", marketplace_id="ATVPDKIKX0DER",
               marketplace="美国")
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store))
    items = asyncio.run(pull.pull(ctx))
    assert len(items) == 1
    assert items[0].sid == "20"
    assert items[0].payload == {"kind": "audit", "account": "B1",
                                "marketplace": "ATVPDKIKX0DER", "audit_day": repository.today()}


def test_pull_uses_detail_marketplace_not_account_platform(store):
    """账号平台是英国、明细站点是美国：payload 取明细站点，不取账号平台。"""
    store.insert("store_info", {"shop_id": "B9", "name": "XY子账号-us", "platform": "亚马逊-英国",
                                "account": "", "expired": 0, "oauth": "", "seen_at": 0})
    bind_store(store, "287", "B9", negative="-9101", marketplace_id="ATVPDKIKX0DER",
               marketplace="美国")
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store))
    items = asyncio.run(pull.pull(ctx))
    assert len(items) == 1
    assert items[0].sid == "287"
    assert items[0].payload == {"kind": "audit", "account": "B9",
                                "marketplace": "ATVPDKIKX0DER", "audit_day": repository.today()}


def test_pull_missing_marketplace_is_skipped_and_logged(store):
    """查不到 marketplace_id 的 sid 不生成明细，记一条可查的排除原因。"""
    store.insert("store_info", {"shop_id": "B8", "name": "NO-LINK", "platform": "亚马逊-美国",
                                "account": "", "expired": 0, "oauth": "", "seen_at": 0})
    bind_store(store, "55", "B8")
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store))
    items = asyncio.run(pull.pull(ctx))
    assert items == []
    [entry] = [entry for entry in ctx.logs if entry[0] == "fba_candidate_excluded"]
    assert entry[1]["sid"] == "55" and entry[1]["account"] == "B8"
    assert "marketplace_id" in entry[1]["reason"]


def _bind_us(store, sid="10", account="B1"):
    store.insert("store_info", {"shop_id": account, "name": account, "platform": "亚马逊-美国",
                                "account": "", "expired": 0, "oauth": "", "seen_at": 0})
    bind_store(store, sid, account, negative="-9001", marketplace_id="ATVPDKIKX0DER",
               marketplace="美国")


def test_pull_skips_site_audited_today(store):
    """今天已核过（无论成功失败）的账号站点不再生成明细，只记一条跳过日志。"""
    _bind_us(store)
    store.insert("fba_cost_audit_day", {
        "account": "B1", "marketplace": "ATVPDKIKX0DER",
        "audited_on": repository.today(), "result": "FAILED", "updated_at": 0})
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store))
    items = asyncio.run(pull.pull(ctx))
    assert items == []
    [entry] = [entry for entry in ctx.logs if entry[0] == "fba_pull_skipped"]
    assert entry[1]["skipped"] == 1 and entry[1]["total"] == 1


def test_pull_skips_failed_site_until_manual_rerun(store):
    """上次结果不是成功：失败/需人工是终态，不每天重发一条框架不会执行的 Item。"""
    _bind_us(store)
    store.insert("fba_cost_audit_day", {
        "account": "B1", "marketplace": "ATVPDKIKX0DER",
        "audited_on": "2000-01-01", "result": "FAILED", "updated_at": 0})
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store))
    assert asyncio.run(pull.pull(ctx)) == []


def test_pull_reopens_site_after_successful_day(store):
    """上次成功、今天还没核 → 同一个稳定 key，payload 带今天的 audit_day（跨天重开）。"""
    _bind_us(store)
    store.insert("fba_cost_audit_day", {
        "account": "B1", "marketplace": "ATVPDKIKX0DER",
        "audited_on": "2000-01-01", "result": "SUCCEEDED", "updated_at": 0})
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store))
    [item] = asyncio.run(pull.pull(ctx))
    assert item.business_key == "audit:B1:ATVPDKIKX0DER"
    assert item.payload["audit_day"] == repository.today()


def test_daily_reopen_uses_existing_notify(store):
    """跨天重开不新增框架方法：成功过的明细收到今天的新 payload，走 notify 现有回队。"""
    _bind_us(store)
    queue = DetailQueue(store)
    yesterday = {"kind": "audit", "account": "B1", "marketplace": "ATVPDKIKX0DER",
                 "audit_day": "2000-01-01"}
    detail_id = queue.notify("fba", "audit:B1:ATVPDKIKX0DER", sid="10", payload=yesterday)
    store.update("detail_task", detail_id, status="SUCCEEDED")
    store.insert("fba_cost_audit_day", {
        "account": "B1", "marketplace": "ATVPDKIKX0DER",
        "audited_on": "2000-01-01", "result": "SUCCEEDED", "updated_at": 0})
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store))
    [item] = asyncio.run(pull.pull(ctx))
    outcome = queue.notify_result("fba", item.business_key, sid=item.sid, payload=item.payload)
    assert outcome.outcome == "requeued"
    assert store.one("SELECT status FROM detail_task WHERE id=?",
                     (detail_id,))["status"] == "QUEUED"


def test_run_submits_and_reads_back(store, monkeypatch, workdir):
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
    assert store.one(
        "SELECT account, marketplace, audited_on, result FROM fba_cost_audit_day") == {
        "account": "B1", "marketplace": "ATVPDKIKX0DER",
        "audited_on": repository.today(), "result": "SUCCEEDED"}


def test_run_window_not_ready_does_not_record_audit_day(store, monkeypatch):
    """借窗/登录未就绪会回队尾，今天还能重跑：不能写“今天已核过”。"""
    async def not_ready(*_args, **_kwargs):
        raise WindowNotReady("窗口未就绪")

    monkeypatch.setattr(run_module.browser, "goto_cost", not_ready)
    ctx = make_ctx(store, FakePage(cost_row(), None))
    with pytest.raises(WindowNotReady):
        asyncio.run(run_module.run(ctx.item, ctx))
    assert store.one("SELECT count(*) AS n FROM fba_cost_audit_day")["n"] == 0


def test_fba_manifest_has_no_submit_gate():
    manifest = json.loads(
        (Path(run_module.__file__).with_name("manifest.json")).read_text(encoding="utf-8"))
    assert all("submit" not in key.lower() for key in manifest)


def test_stage_does_not_precreate_transfer():
    calls = []

    async def tool(name, **params):
        calls.append((name, params))
        assert name == "browser.evaluate"
        return json.dumps({"received": 1})

    ctx = Ctx.for_test(sleep=_no_sleep, tool=tool, shop_id="1050")
    asyncio.run(submit_module._stage(ctx, b"abc"))

    first = calls[0][1]["expression"]
    assert "__fbaUpload[" not in first


def test_run_readback_mismatch_is_needs_review(store, monkeypatch, workdir):
    monkeypatch.setattr(submit_module, "EVIDENCE", workdir / "fba")
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(template_bytes()))
    fake = FakePage(cost_row(), readback_row("12.00"))
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, NeedsReview), getattr(result, "reason", result)
    assert "回读未确认" in result.reason
    row = store.one("SELECT audited_on, result FROM fba_cost_audit_day")
    assert row == {"audited_on": repository.today(), "result": "NEEDS_REVIEW"}


def test_skipped_reason_counts():
    """原因文案按 run 2051 的三类计数输出。"""
    assert run_module._skipped({"existing": 139, "readback_only": 53,
                                "delisted": 89, "other": 0}) == \
        "已有申请 139、回读 53、下架跳过 89"


def test_run_all_prices_delisted_is_succeeded(store, monkeypatch):
    """全部候选都明确查不到价格（下架）→ 无需调整，不是失败。"""
    async def delisted(ctx, erp, merchant, site, items):
        return {item["fnsku"]: (None, "领星没有对应 Listing；SP-API 404：Listing 不存在", True, False)
                for item in items}

    monkeypatch.setattr(audit_module.price, "lookup_many", delisted)
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(b""))
    row = cost_row()
    row["isLowConfidenceAspCost"] = True
    fake = FakePage(row, None)
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, Succeeded), getattr(result, "reason", result)
    assert result.evidence == "无需调整：已有申请 0、回读 0、下架跳过 1"
    assert ctx.submitted is False


def test_run_partial_delisted_with_upload_is_succeeded(store, monkeypatch, workdir):
    """部分下架跳过、部分正常上传 → 成功，且计数正确。"""
    monkeypatch.setattr(submit_module, "EVIDENCE", workdir / "fba")
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(template_bytes()))

    async def delisted(ctx, erp, merchant, site, items):
        return {item["fnsku"]: (None, "领星没有对应 Listing；SP-API 404：Listing 不存在", True, False)
                for item in items}

    monkeypatch.setattr(audit_module.price, "lookup_many", delisted)
    prepared_row = cost_row()
    delisted_row = cost_row()
    delisted_row.update({"fnsku": "F2", "msku": "SKU-2", "asin": "A2",
                         "isLowConfidenceAspCost": True})
    fake = FakePage(prepared_row, readback_row("13.00"))
    fake.rows = [prepared_row, delisted_row]
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, Succeeded), getattr(result, "reason", result)
    assert "提交 1 条，回读一致" in result.evidence
    assert "下架跳过 1" in result.evidence
    assert ctx.submitted is True


class OfferErp(FakeSpErp):
    """SP-API 原文（2026-11-23 抓取）：按需返回 summaries/purchasable_offer/offers。"""

    def __init__(self, summaries, offers=None, top_offers=None):
        self.summaries = summaries
        self.purchasable = offers
        self.top = [] if top_offers is None else top_offers

    def request(self, **fields):
        return {"status": 200, "body": {"sku": "SKU-1", "summaries": self.summaries,
                "attributes": {"purchasable_offer": self.purchasable}, "offers": self.top}}


def lingxing_row(price, **extra):
    row = {"sid": "519", "seller_sku": "SKU-1", "asin": "A1", "fnsku": "F1",
           "price": price, "regular_price": price, "listing_price": price,
           "landed_price": price, "currency_code": "USD", "is_delete": "0",
           "marketplace": "ATVPDKIKX0DER"}
    row.update(extra)
    return row


def test_price_zero_on_both_sides_is_no_price_skip():
    """原文：领星四个价格字段 0.00 + SP-API 摘要存在但 purchasable_offer/offers 全空。"""
    item = {**price_item(), "sid": "519"}
    response = {"total": 1, "data": [lingxing_row("0.00")]}
    listing, reason, not_found, no_price = price_module.lingxing_candidate(
        item, response, site="US")
    assert listing is None and not_found is False and no_price is True
    assert reason == price_module.LINGXING_ZERO_PRICE
    summaries = [{"marketplaceId": "ATVPDKIKX0DER", "fnSku": "F1", "asin": "A1"}]
    listing, reason, not_found, no_price = asyncio.run(price_module._sp_api(
        Ctx.for_test(sleep=_no_sleep, services=services(Store(":memory:")), shop_id="1"),
        OfferErp(summaries, offers=None, top_offers=[]), "M1", "US", price_item()))
    assert listing is None and not_found is False and no_price is True
    assert reason == price_module.SP_API_NO_OFFER


def test_price_one_side_has_price_is_not_skip():
    item = {**price_item(), "sid": "519"}
    response = {"total": 1, "data": [lingxing_row("0.00")]}
    _, _, not_found, no_price = price_module.lingxing_candidate(item, response, site="US")
    offers = [{"marketplace_id": "ATVPDKIKX0DER", "audience": "ALL", "currency": "USD",
               "our_price": [{"schedule": [{"value_with_tax": 20.1}]}]}]
    listing, _, _, sp_no_price = asyncio.run(price_module._sp_api(
        Ctx.for_test(sleep=_no_sleep, services=services(Store(":memory:")), shop_id="1"),
        OfferErp([{"marketplaceId": "ATVPDKIKX0DER", "fnSku": "F1", "asin": "A1"}],
                offers=offers), "M1", "US", price_item()))
    assert listing and listing["price"] == "20.1"
    assert no_price is True and sp_no_price is False


def test_price_negative_or_zero_is_not_zero_field_skip():
    item = {**price_item(), "sid": "519"}
    row = lingxing_row("-1.00")
    _, reason, _, no_price = price_module.lingxing_candidate(
        item, {"total": 1, "data": [row]}, site="US")
    assert no_price is False and "负数" in reason
    row = lingxing_row("0.00", regular_price="9.99")
    _, _, _, no_price = price_module.lingxing_candidate(
        item, {"total": 1, "data": [row]}, site="US")
    assert no_price is False


def test_run_no_price_rows_are_skipped_not_failed(store, monkeypatch):
    async def lookup(_ctx, _erp, _merchant, _site, items):
        return {item["fnsku"]: (None, "领星：四个价格字段全为 0；SP-API：无售价", False, True)
                for item in items}

    monkeypatch.setattr(audit_module.price, "lookup_many", lookup)
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(b""))
    row = cost_row()
    row["isLowConfidenceAspCost"] = True
    fake = FakePage(row, None)
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, Succeeded), getattr(result, "reason", result)
    assert "无价跳过 1" in result.evidence


def test_audit_counts_b2b_price_rows(store, monkeypatch):
    listing = {"price": "45.99", "currency": "USD",
               "observedAt": "2026-11-23T00:00:00+00:00", "evidence": "",
               "listingUpdatedAt": "2026-10-01T00:00:00Z", "priceBasis": "B2B",
               "source": "SP_API_LISTING_PRICE"}

    async def b2b(ctx, erp, merchant, site, items):
        return {item["fnsku"]: (listing, "", False, False) for item in items}

    monkeypatch.setattr(audit_module.price, "lookup_many", b2b)
    row = cost_row()
    row["isLowConfidenceAspCost"] = True
    fake = FakePage(row, None)
    ctx = make_ctx(store, fake)
    result = asyncio.run(audit_module.collect(
        ctx, TIMING, lambda: FakeErp(b""), "https://sellercentral.amazon.com",
        "ATVPDKIKX0DER"))
    assert result["b2b"] == 1
    assert any(action == "fba_price_b2b" for action, _content in ctx.logs)


def test_run_price_error_is_failed_not_delisted(store, monkeypatch):
    """非 404 的价格异常不得算下架，必须停下报告。"""
    async def error(ctx, erp, merchant, site, items):
        return {item["fnsku"]: (None, "SP-API 售价查询失败：HTTP 403 Forbidden", False, False)
                for item in items}

    monkeypatch.setattr(audit_module.price, "lookup_many", error)
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(b""))
    row = cost_row()
    row["isLowConfidenceAspCost"] = True
    fake = FakePage(row, None)
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, Failed), getattr(result, "reason", result)
    assert "未算下架" in result.reason and "403" in result.reason


def test_run_price_error_lists_msku_once_per_reason(store, monkeypatch):
    """同类价格异常只写一次原因，后面列受影响 MSKU；不重复整句。"""
    async def error(ctx, erp, merchant, site, items):
        return {item["fnsku"]: (None, "SP-API 404：Listing 不存在", False, False)
                for item in items}

    monkeypatch.setattr(audit_module.price, "lookup_many", error)
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(b""))
    rows = []
    for index in (1, 2, 3):
        row = cost_row()
        row.update({"fnsku": f"F{index}", "msku": f"SKU-{index}", "asin": f"A{index}",
                    "isLowConfidenceAspCost": True})
        rows.append(row)
    fake = FakePage(rows[0], None)
    fake.rows = rows
    ctx = make_ctx(store, fake)
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, Failed), getattr(result, "reason", result)
    assert result.reason.count("SP-API 404：Listing 不存在") == 1
    for index in (1, 2, 3):
        assert f"SKU-{index}" in result.reason


def test_blocked_message_caps_msku_list():
    """同类原因最多列 20 个 MSKU，其余只给数量。"""
    collected = {"price_error": 25,
                 "price_failed_items": [(f"SKU-{i}", "SP-API 404：Listing 不存在")
                                        for i in range(25)]}
    result = run_module._blocked(collected)
    assert result.reason.count("SP-API 404：Listing 不存在") == 1
    assert "SKU-0" in result.reason and "SKU-20" not in result.reason
    assert "等 25 个" in result.reason


def test_sp_api_lookup_returns_listing(store):
    item = {"merchant": "amzn1.merchant.o.M1", "marketplace": "ATVPDKIKX0DER",
            "msku": "SKU-1", "asin": "A1", "fnsku": "F1", "currency": "USD"}
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    listing, reason, not_found, no_price = asyncio.run(
        price_module._sp_api(ctx, FakeSpErp(), item["merchant"], "US", item))
    assert reason == "" and not_found is False
    assert listing["source"] == "SP_API_LISTING_PRICE"
    assert listing["price"] == "20.1"


def price_item():
    return {"merchant": "M1", "marketplace": "ATVPDKIKX0DER", "msku": "SKU-1",
            "asin": "A1", "fnsku": "F1", "currency": "USD"}


B2B_SKU = "M6-PS000111_ZH_AN_ABCD-ZD-US"


def _b2b_erp(sku=B2B_SKU, *, audience="B2B", offers=None):
    class Erp(FakeSpErp):
        def request(self, **fields):
            body = super().request(**fields)
            body["body"]["sku"] = sku
            if offers is None:
                body["body"]["attributes"]["purchasable_offer"] = [{
                    "marketplace_id": "ATVPDKIKX0DER", "audience": audience,
                    "currency": "USD",
                    "our_price": [{"schedule": [{"value_with_tax": 45.99}]}]}]
            else:
                body["body"]["attributes"]["purchasable_offer"] = offers
            return body
    return Erp()


def test_sp_api_b2b_only_uses_b2b_price(store):
    item = {**price_item(), "msku": B2B_SKU}
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    listing, reason, not_found, no_price = asyncio.run(
        price_module._sp_api(ctx, _b2b_erp(), item["merchant"], "US", item))
    assert reason == "" and not_found is False
    assert listing["price"] == "45.99" and listing["priceBasis"] == "B2B"
    assert listing["currency"] == "USD"


def test_sp_api_prefers_all_over_b2b(store):
    offers = [
        {"marketplace_id": "ATVPDKIKX0DER", "audience": "ALL", "currency": "USD",
         "our_price": [{"schedule": [{"value_with_tax": 20.1}]}]},
        {"marketplace_id": "ATVPDKIKX0DER", "audience": "B2B", "currency": "USD",
         "our_price": [{"schedule": [{"value_with_tax": 45.99}]}]},
    ]
    item = {**price_item(), "msku": B2B_SKU}
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    listing, reason, _nf, _np = asyncio.run(
        price_module._sp_api(ctx, _b2b_erp(offers=offers), item["merchant"], "US", item))
    assert reason == "" and listing["price"] == "20.1" and listing["priceBasis"] == "ALL"


def test_sp_api_multiple_b2b_prices_is_failed(store):
    offers = [
        {"marketplace_id": "ATVPDKIKX0DER", "audience": "B2B", "currency": "USD",
         "our_price": [{"schedule": [{"value_with_tax": 45.99}]}]},
        {"marketplace_id": "ATVPDKIKX0DER", "audience": "B2B", "currency": "USD",
         "our_price": [{"schedule": [{"value_with_tax": 46.99}]}]},
    ]
    item = {**price_item(), "msku": B2B_SKU}
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    listing, reason, not_found, no_price = asyncio.run(
        price_module._sp_api(ctx, _b2b_erp(offers=offers), item["merchant"], "US", item))
    assert listing is None and not_found is False
    assert reason == f"B2B 价不唯一：{B2B_SKU}"


def test_price_lingxing_without_sid_does_not_query_sellers(store, monkeypatch):
    calls = []

    class Client:
        def sellers(self):
            calls.append("sellers")
            raise AssertionError("缺 sid 不应再查店铺目录")

    monkeypatch.setattr(price_module, "_lingxing_client", lambda services: Client())
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    item = {**price_item(), "sid": ""}
    listing, reason, not_found, no_price = asyncio.run(
        price_module._lingxing(ctx, "M1", item, "US"))
    assert listing is None and not_found is False
    assert "sid 必须是正数" in reason
    assert calls == []


def test_price_lingxing_error_reason_includes_body(store, monkeypatch):
    class Client:
        def listings(self, sid, skus):
            raise LingxingError("领星业务码 3001008", code=3001008,
                                body={"code": 3001008, "msg": "rate limited"})

    monkeypatch.setattr(price_module, "_lingxing_client", lambda services: Client())
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    item = {**price_item(), "sid": "123"}
    listing, reason, not_found, no_price = asyncio.run(
        price_module._lingxing(ctx, "M1", item, "US"))
    assert listing is None and not_found is False
    assert "领星 Listing 查询失败" in reason and "rate limited" in reason



class NetworkLingxing:
    """领星客户端：调用即超时，模拟网络/临时故障。"""

    def sellers(self):
        raise CDPTimeout("领星店铺目录超过 30 秒未返回")

    def listings(self, sid, skus):
        raise CDPTimeout("领星 Listing 超过 30 秒未返回")


class NotFoundErp(FakeSpErp):
    def request(self, **fields):
        raise ErpError("智易飞返回 HTTP 404：Not Found", status=404, code=404)


def test_price_lookup_network_error_requeues_as_transient(store, monkeypatch):
    monkeypatch.setattr(price_module, "_lingxing_client", lambda services: NetworkLingxing())
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    with pytest.raises(Transient):
        asyncio.run(price_module.lookup_many(ctx, FakeSpErp(), "M1", "US",
                                             [{**price_item(), "sid": "123"}]))


class ServerErrorErp(FakeSpErp):
    def request(self, **fields):
        raise ErpError("智易飞返回 HTTP 500：Internal Server Error", status=500, code=500)


class TimeoutErp(FakeSpErp):
    def request(self, **fields):
        raise TimeoutError("SP-API 超时")


class LingxingSellers:
    def sellers(self):
        return {"data": [{"seller_id": "M1", "marketplace_id": "ATVPDKIKX0DER", "sid": "123"}]}


class SummaryErp(FakeSpErp):
    """SP-API 原文：只保留 summaries，purchasable_offer/offers 为空（见 2026-11-23 抓取）。"""

    def __init__(self, summaries):
        self.summaries = summaries

    def request(self, **fields):
        return {"status": 200, "body": {"sku": "SKU-1", "summaries": self.summaries,
                                        "attributes": {"purchasable_offer": None}, "offers": []}}


def test_price_sp_api_missing_summary_for_target_marketplace(store):
    """目标站点无摘要（实测 IT 站 summaries=[]）单独报原因，不与多条混在一起。"""
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    listing, reason, not_found, no_price = asyncio.run(
        price_module._sp_api(ctx, SummaryErp([]), "M1", "US", price_item()))
    assert listing is None
    assert reason == "SP-API 目标站点无摘要" and not_found is False


def test_price_sp_api_multiple_summaries_for_target_marketplace(store):
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    two = [{"marketplaceId": "ATVPDKIKX0DER", "fnSku": "F1", "asin": "A1"},
           {"marketplaceId": "ATVPDKIKX0DER", "fnSku": "F1", "asin": "A1"}]
    listing, reason, not_found, no_price = asyncio.run(
        price_module._sp_api(ctx, SummaryErp(two), "M1", "US", price_item()))
    assert listing is None
    assert reason == "SP-API 目标站点摘要多条" and not_found is False


def test_price_sp_api_not_found_is_delisted(store):
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    listing, reason, not_found, no_price = asyncio.run(
        price_module._sp_api(ctx, NotFoundErp(), "M1", "US", price_item()))
    assert listing is None
    assert reason == price_module.SP_API_NOT_FOUND and not_found is True


def test_price_sp_api_500_is_not_delisted(store):
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    listing, reason, not_found, no_price = asyncio.run(
        price_module._sp_api(ctx, ServerErrorErp(), "M1", "US", price_item()))
    assert listing is None
    assert not_found is False
    assert "500" in reason


def test_price_sp_api_timeout_is_not_delisted(store):
    ctx = Ctx.for_test(sleep=_no_sleep, services=services(store), shop_id="1050")
    with pytest.raises(Transient):
        asyncio.run(price_module._sp_api(ctx, TimeoutErp(), "M1", "US", price_item()))


def test_price_lingxing_missing_listing_is_not_found():
    item = {"merchant": "amzn1.merchant.o.M1", "marketplace": "ATVPDKIKX0DER", "sid": "123",
            "msku": "SKU-1", "asin": "A1", "fnsku": "F1", "currency": "USD"}
    listing, reason, not_found, no_price = price_module.lingxing_candidate(
        item, {"success": True, "total": 0, "data": []}, site="US")
    assert listing is None
    assert reason == price_module.LINGXING_NOT_FOUND and not_found is True


def test_price_lingxing_multiple_listings_is_not_delisted():
    item = {"merchant": "amzn1.merchant.o.M1", "marketplace": "ATVPDKIKX0DER",
            "msku": "SKU-1", "asin": "A1", "fnsku": "F1", "currency": "USD", "sid": "123"}
    rows = [{"sid": "123", "seller_sku": "SKU-1"}, {"sid": "123", "seller_sku": "SKU-1"}]
    listing, reason, not_found, no_price = price_module.lingxing_candidate(
        item, {"success": True, "total": 2, "data": rows}, site="US")
    assert listing is None
    assert not_found is False
    assert "多个" in reason


def test_price_lingxing_matches_store_and_msku():
    """同 MSKU 在两个店铺各 1 条：只取明细正数 sid 的那条。"""
    item = {"merchant": "amzn1.merchant.o.M1", "marketplace": "ATVPDKIKX0DER",
            "msku": "SKU-1", "asin": "A1", "fnsku": "F1", "currency": "USD", "sid": "123"}
    rows = [
        {"sid": "123", "seller_sku": "SKU-1", "asin": "A1", "fnsku": "F1",
         "currency_code": "USD", "is_delete": 0, "price": "20.10", "marketplace": "US"},
        {"sid": "456", "seller_sku": "SKU-1", "asin": "A1", "fnsku": "F1",
         "currency_code": "USD", "is_delete": 0, "price": "99.00", "marketplace": "US"},
    ]
    listing, reason, not_found, no_price = price_module.lingxing_candidate(
        item, {"success": True, "total": 2, "data": rows}, site="US")
    assert listing is not None and reason == "" and not_found is False
    assert listing["price"] == "20.10"
    assert "sid=123" in listing["evidence"]


def test_price_lingxing_other_store_only_is_not_found():
    """目标正数 sid 本店 0 条，即使别的店铺有同 MSKU，也算 not_found。"""
    item = {"merchant": "amzn1.merchant.o.M1", "marketplace": "ATVPDKIKX0DER",
            "msku": "SKU-1", "asin": "A1", "fnsku": "F1", "currency": "USD", "sid": "123"}
    rows = [{"sid": "456", "seller_sku": "SKU-1"}]
    listing, reason, not_found, no_price = price_module.lingxing_candidate(
        item, {"success": True, "total": 1, "data": rows}, site="US")
    assert listing is None
    assert reason == price_module.LINGXING_NOT_FOUND and not_found is True


def test_run_price_network_error_requeues_as_transient(store, monkeypatch):
    monkeypatch.setattr(price_module, "_lingxing_client", lambda services: NetworkLingxing())
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeSpErp())
    row = cost_row()
    row["isLowConfidenceAspCost"] = True
    fake = FakePage(row, None)
    ctx = make_ctx(store, fake)
    with pytest.raises(Transient):
        asyncio.run(run_module.run(ctx.item, ctx))


def test_audit_only_reads_detail_site(store, monkeypatch):
    """账号目录有多站点时，一条明细只读自己站点，并用明细站点查价。"""
    fake = FakePage(cost_row(), None)
    row = cost_row()
    row["isLowConfidenceAspCost"] = True
    fake.row = row
    fake.catalog = {**fake.catalog, "marketplaces": [
        {"id": "1", "label": "US", "merchants": ["M1"]},
        {"id": "3", "label": "UK", "merchants": ["M1"]}]}
    seen = []

    async def lookup(_ctx, _erp, merchant, site, items):
        seen.append(site)
        return {item["fnsku"]: (None, "", False, False) for item in items}

    monkeypatch.setattr(audit_module.price, "lookup_many", lookup)
    ctx = make_ctx(store, fake)
    result = asyncio.run(audit_module.collect(ctx, TIMING, lambda: FakeErp(b""),
                                              "https://sellercentral.amazon.com",
                                              "ATVPDKIKX0DER"))
    assert result["matched"] is True
    assert result["markets"] == 1
    summaries = [params["expression"] for name, params in fake.calls
                 if name == "browser.evaluate" and "inventoryCostSummary" in params["expression"]]
    assert summaries and all('"marketplaceId": "1"' in text for text in summaries)
    assert not any('"marketplaceId": "3"' in text for text in summaries)
    assert seen == ["US"]


def test_run_detail_site_missing_from_catalog_is_skipped(store):
    fake = FakePage(cost_row(), None)
    fake.catalog = {**fake.catalog, "marketplaces": [
        {"id": "1", "label": "US", "merchants": ["M1"]}]}
    ctx = make_ctx(store, fake)
    ctx.item = Item(business_key="audit:B1:A1F83G8C2ARO7P", sid="10",
                    payload={"kind": "audit", "account": "B1",
                             "marketplace": "A1F83G8C2ARO7P", "audit_day": repository.today()})
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, Succeeded)
    assert result.evidence == "站点无成本页"


def test_audit_reads_cost_without_marketplace_dropdown(store):
    fake = FakePage(cost_row(), None)
    ctx = make_ctx(store, fake)
    result = asyncio.run(audit_module.collect(ctx, TIMING, lambda: FakeErp(b""),
                                              "https://sellercentral.amazon.com",
                                              "ATVPDKIKX0DER"))
    assert result["rows"] == 1
    assert result["candidates"] == 1
    assert result["prepared"] and result["skipped"] == 0
    expressions = [params["expression"] for name, params in fake.calls
                   if name == "browser.evaluate"]
    assert not any("MARKETPLACE_NOT_SELECTED" in expression for expression in expressions)
    assert store.one("SELECT count(*) AS n FROM fba_cost_candidate")["n"] == 1


def test_audit_skips_multi_merchant_without_page_selection(store):
    fake = FakePage(cost_row(), None)
    fake.catalog = {**fake.catalog,
                    "marketplaces": [{"id": "M1", "label": "US", "merchants": ["A", "B"]}]}
    ctx = make_ctx(store, fake)
    result = asyncio.run(audit_module.collect(ctx, TIMING, lambda: FakeErp(b""),
                                              "https://sellercentral.amazon.com",
                                              "ATVPDKIKX0DER"))
    assert result["rows"] == 0
    assert result["candidates"] == 0
    assert result["skipped"] == 1
    assert store.one("SELECT count(*) AS n FROM fba_cost_candidate")["n"] == 0


def test_audit_uses_unique_page_selection_for_multi_merchant(store):
    fake = FakePage(cost_row(), None)
    fake.catalog = {**fake.catalog, "current": "M1", "selected": ["B"],
                    "marketplaces": [{"id": "M1", "label": "US", "merchants": ["A", "B"]}]}
    ctx = make_ctx(store, fake)
    result = asyncio.run(audit_module.collect(ctx, TIMING, lambda: FakeErp(b""),
                                              "https://sellercentral.amazon.com",
                                              "ATVPDKIKX0DER"))
    assert result["rows"] == 1
    assert result["skipped"] == 0
    assert store.one("SELECT merchant FROM fba_cost_candidate")["merchant"] == "B"


def test_audit_session_loss_raises_window_not_ready(store):
    fake = FakePage(cost_row(), None)
    fake.login_error = "STORE_LOGIN_REQUIRED"
    ctx = make_ctx(store, fake)
    with pytest.raises(WindowNotReady):
        asyncio.run(audit_module.collect(ctx, TIMING, lambda: FakeErp(b""),
                                         "https://sellercentral.amazon.com",
                                         "ATVPDKIKX0DER"))
    # 会话失效不是临时网络故障：CATALOG 只调用一次，不触发 2/5/15 的当场重试。
    catalog = [params["expression"] for name, params in fake.calls
               if name == "browser.evaluate" and "COST_PAGE_HEALTH" not in
               params.get("expression", "") and "marketplaceMerchants" in
               params.get("expression", "")]
    assert len(catalog) == 1


def test_page_scripts_do_not_judge_login_but_report_session_and_network():
    # 会话是否可用由 tools/connectors 的 gate 与异常标记决定；页面脚本只上报结果。
    assert "redirect: 'manual'" in page.API_HELPERS
    assert "response.type === 'opaqueredirect'" in page.API_HELPERS
    assert "response.status === 0" in page.API_HELPERS
    assert "throw Error('READ_FAILED_401:'" in page.API_HELPERS
    assert "throw Error('NETWORK:'" in page.API_HELPERS
    assert "API_NOT_JSON" in page.API_HELPERS
    for marker in ("STORE_LOGIN_REQUIRED", "/ap/signin", "validateCaptcha", "fbaPage"):
        assert marker not in page.API_HELPERS
        assert marker not in page.HEALTH
    calls = []

    async def tool(name, **params):
        calls.append(name)
        raise CDPSessionUnavailable("页面脚本出错：Error: READ_FAILED_401:https://x")

    ctx = Ctx.for_test(sleep=_no_sleep, tool=tool, shop_id="1050")
    with pytest.raises(WindowNotReady):
        asyncio.run(browser_module.evaluate(ctx, page.HEALTH))
    assert calls == ["browser.evaluate"]


@pytest.mark.parametrize("error", [
    CDPPortUnavailable("读取 http://127.0.0.1:36005/json 失败：<urlopen error [WinError 10061] "
                       "由于目标计算机积极拒绝，无法连接。>"),
    CDPPortUnavailable("连接调试端口 127.0.0.1:9222 失败：目标计算机积极拒绝"),
])
def test_cdp_port_unavailable_is_window_not_ready(error):
    calls = []

    async def tool(name, **params):
        calls.append(name)
        raise error

    ctx = Ctx.for_test(sleep=_no_sleep, tool=tool, shop_id="1050")
    with pytest.raises(WindowNotReady):
        asyncio.run(browser_module.evaluate(ctx, page.HEALTH))
    assert len(calls) == 1          # 窗口问题不按 2/5/15 当场重试


def test_wrapped_port_error_is_window_not_ready():
    """异常链里包着端口错误也要按统一 classify 归到 WindowNotReady。"""

    async def tool(name, **params):
        port = CDPPortUnavailable("读取 http://127.0.0.1:36005/json 失败：[WinError 10061]")
        raise RuntimeError("页面工具包装失败") from port

    ctx = Ctx.for_test(sleep=_no_sleep, tool=tool, shop_id="1050")
    with pytest.raises(WindowNotReady):
        asyncio.run(browser_module.evaluate(ctx, page.HEALTH))


def test_network_error_and_cdp_timeout_are_transient():
    for error in (CDPNetworkError("页面脚本出错：TypeError: Failed to fetch"),
                  CDPTimeout("Page.navigate 超过 30 秒未返回"),
                  TimeoutError("timed out")):
        async def tool(name, **params):
            raise error

        ctx = Ctx.for_test(sleep=_no_sleep, tool=tool, shop_id="1050")
        with pytest.raises(Transient):
            asyncio.run(browser_module.evaluate(ctx, "x", readonly=False))


def test_login_marker_wins_over_network_text():
    error = CDPSessionUnavailable(
        "页面脚本出错：Error: STORE_LOGIN_REQUIRED\nTypeError: Failed to fetch")
    calls = []

    async def tool(name, **params):
        calls.append(name)
        raise error

    ctx = Ctx.for_test(sleep=_no_sleep, tool=tool, shop_id="1050")
    with pytest.raises(WindowNotReady) as caught:
        asyncio.run(browser_module.evaluate(ctx, "x"))
    assert "Failed to fetch" in str(caught.value)
    assert len(calls) == 1


def test_goto_cost_opens_cost_page_on_enter_store_origin(store, monkeypatch):
    cases = [
        ("A1VC38T7YXB528", "https://sellercentral.amazon.co.jp"),
        ("AMEN7PMS3EDWL", "https://sellercentral-europe.amazon.com"),
        ("A1F83G8C2ARO7P", "https://sellercentral.amazon.co.uk"),
    ]
    for marketplace_id, origin in cases:
        async def enter(_ctx, _marketplace_id, _timeout=None, result=origin):
            return result

        paths = []

        async def opened(_ctx, got_origin, path, got_marketplace, _timeout):
            paths.append((got_origin, path, got_marketplace))
            return got_origin + path

        monkeypatch.setattr(login, "enter_store", enter)
        monkeypatch.setattr(login, "open_seller_page", opened)

        async def tool(name, **params):
            if name == "browser.evaluate":
                assert "COST_PAGE_HEALTH" in params["expression"]
                return json.dumps({"origin": origin})
            raise AssertionError(name)

        ctx = Ctx.for_test(sleep=_no_sleep, tool=tool, services=services(store), shop_id="1050")
        got, problem = asyncio.run(
            browser_module.goto_cost(ctx, marketplace_id, TIMING["login_wait_seconds"]))
        assert problem is None and got == origin
        assert paths == [(origin, "/inventory-reimbursement/cost-management", marketplace_id)]


def test_goto_cost_passkey_raises_login_needs_review(store, monkeypatch):
    async def enter(_ctx, _marketplace_id, _timeout=None):
        raise login.LoginNeedsReview("Seller Central 要求使用 Passkey 完成登录")

    monkeypatch.setattr(login, "enter_store", enter)
    ctx = Ctx.for_test(sleep=_no_sleep, tool=None, services=services(store), shop_id="1050")
    with pytest.raises(login.LoginNeedsReview) as caught:
        asyncio.run(browser_module.goto_cost(ctx, "ATVPDKIKX0DER", 1))
    assert "Passkey" in str(caught.value)


def test_goto_cost_enter_store_business_failure_is_failed(store, monkeypatch):
    async def enter(_ctx, _marketplace_id, _timeout=None):
        return Failed("账号无该站点权限")

    monkeypatch.setattr(login, "enter_store", enter)
    ctx = Ctx.for_test(sleep=_no_sleep, tool=None, services=services(store), shop_id="1050")
    origin, problem = asyncio.run(browser_module.goto_cost(ctx, "ATVPDKIKX0DER", 1))
    assert origin == "" and isinstance(problem, Failed)
    assert problem.reason == "账号无该站点权限"


def test_run_login_needs_review(store, monkeypatch):
    async def collect(_ctx, _timing, _erp, _origin, _marketplace):
        raise login.LoginNeedsReview("Seller Central 要求使用 Passkey")

    monkeypatch.setattr(audit_module, "collect", collect)
    ctx = make_ctx(store, FakePage(cost_row(), None))
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, NeedsReview) and "Passkey" in result.reason


def test_signin_landing_requeues_as_window_without_failed_round(store, monkeypatch):
    from types import SimpleNamespace

    from agent_platform.framework.runner import Employee, Runner

    async def not_logged(_ctx, _marketplace, _timeout=None):
        raise WindowNotReady("店铺窗口没有完成登录，无法进入成本页")

    monkeypatch.setattr(login, "enter_store", not_logged)

    async def tool(name, run_id, **params):
        raise AssertionError(f"未登录就不应触碰页面：{name}")

    async def run(item, ctx):
        await browser_module.goto_cost(ctx, "ATVPDKIKX0DER", TIMING["login_wait_seconds"])

    class Windows:
        def shop_of(self, sid):
            return "shop-" + sid

        def blocked(self, shop_id, extra_busy=0):
            return None

        def mark_blocked(self, shop_id, reason):
            return None

        async def borrow(self, run_id, sid):
            return SimpleNamespace(id=1, run_id=run_id, shop_id="shop-" + sid)

        async def give_back(self, lease):
            return None

    queue = DetailQueue(store)
    runner = Runner(queue, Windows(), {"fba": Employee("fba", pull=_no_pull, run=run)},
                    concurrency=1, detail_timeout=2, borrow_timeout=1, lease_seconds=30,
                    pull_timeout=1, tool=tool, services=services(store), sleep=_no_sleep)
    detail_id = queue.notify("fba", "audit:signin", sid="10",
                             payload={"kind": "audit", "account": "B1",
                                      "marketplace": "ATVPDKIKX0DER",
                                      "audit_day": repository.today()})

    async def tick():
        await runner.tick()
        await runner.drain()

    asyncio.run(tick())
    row = store.one("SELECT status, attempts, window_waits, transient_rounds, reason "
                    "FROM detail_task WHERE id=?", (detail_id,))
    assert row["status"] == "QUEUED"
    assert row["window_waits"] == 1
    assert row["transient_rounds"] == 0
    assert row["attempts"] == 1
    assert "登录" in row["reason"]


@pytest.mark.parametrize("script", [
    page.HEALTH, page.CATALOG, page.SCOPE, page.SUMMARY, page.READBACK, page.REPORT, page.UPLOAD])
def test_api_scripts_report_session_and_json_failures(script):
    # 登录/会话判定不在员工页面脚本里：只上报会话不可用标记、网络错误和非 JSON。
    assert "STORE_LOGIN_REQUIRED" not in script
    assert "/ap/signin" not in script
    assert "validateCaptcha" not in script
    assert "response.redirected" in script
    assert "throw Error('READ_FAILED_" in script
    assert "JSON.parse(text)" in script


def test_evaluate_timeout_retries_then_transient():
    calls = []
    sleeps = []

    async def tool(name, **params):
        calls.append(name)
        raise TimeoutError("页面读取超时")

    async def sleep(seconds):
        sleeps.append(seconds)

    ctx = Ctx.for_test(sleep=sleep, tool=tool, shop_id="1050")
    with pytest.raises(Transient):
        asyncio.run(browser_module.evaluate(ctx, "(() => '{}')()"))
    assert len(calls) == 4
    assert sleeps == [2, 5, 15]


def test_evaluate_timeout_retries_then_succeeds():
    calls = []
    sleeps = []

    async def tool(name, **params):
        calls.append(name)
        if len(calls) < 3:
            raise TimeoutError("页面读取超时")
        return json.dumps({"ok": True})

    async def sleep(seconds):
        sleeps.append(seconds)

    ctx = Ctx.for_test(sleep=sleep, tool=tool, shop_id="1050")
    assert asyncio.run(browser_module.evaluate(ctx, "(() => '{}')()")) == {"ok": True}
    assert len(calls) == 3
    assert sleeps == [2, 5]


def test_report_and_upload_wait_for_csrf_token():
    for script in (page.REPORT, page.UPLOAD):
        assert "fbaToken(20000)" in script
        assert "CSRF_TOKEN_REQUIRED" in script
        assert 'meta[name="anti-csrftoken-a2z"]' in script


def test_report_non_object_body_is_not_ready_not_login():
    # 非 JSON 文本已在 fbaJson 里按会话不可用上报；能走到这里的只有
    # 200 + 合法 JSON 的 null/非对象，属于报告未生成，必须走 Transient。
    assert "REPORT_RESPONSE_NOT_JSON" not in page.REPORT
    assert "typeof body !== 'object'" in page.REPORT
    assert "readyToDownload: false" in page.REPORT


def test_readback_timeout_requeues_as_transient(store):
    store.insert("fba_cost_attempt", {
        "batch_id": "b1", "sid": "10", "merchant": "M1", "marketplace": "M1",
        "fnsku": "F1", "asin": "A1", "msku": "SKU-1", "target": "13.00",
        "before_cost": "10", "currency": "USD", "state": "STARTED",
        "created_at": 0, "updated_at": 0})
    calls = []

    async def tool(name, **params):
        calls.append((name, params.get("expression", "")))
        if name == "browser.goto":
            return {"url": params["url"]}
        if "COST_PAGE_HEALTH" in params.get("expression", ""):
            return json.dumps({"origin": "https://sellercentral.amazon.com",
                               "href": "https://sellercentral.amazon.com/x"})
        raise TimeoutError("页面读取超时")

    ctx = Ctx.for_test(sleep=_no_sleep, tool=tool, services=services(store), shop_id="1050")
    with pytest.raises(Transient):
        asyncio.run(readback_module.readback(ctx, "10",
                                             "https://sellercentral.amazon.com",
                                             "ATVPDKIKX0DER"))
    readback_calls = [call for call in calls
                      if call[0] == "browser.evaluate" and "const wanted" in call[1]]
    assert len(readback_calls) == 4


def test_submit_report_not_ready_requeues_as_transient(store, monkeypatch, workdir):
    monkeypatch.setattr(submit_module, "EVIDENCE", workdir / "fba")
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(template_bytes()))
    fake = FakePage(cost_row(), readback_row("13.00"))
    fake.report_ready = False
    ctx = make_ctx(store, fake)
    with pytest.raises(Transient):
        asyncio.run(run_module.run(ctx.item, ctx))
    assert store.one("SELECT count(*) AS n FROM fba_cost_batch")["n"] == 0
    assert store.one("SELECT count(*) AS n FROM fba_cost_attempt")["n"] == 0
    assert store.one("SELECT state FROM fba_cost_candidate")["state"] == "PREPARED_NOT_SUBMITTED"


def test_submit_network_before_submit_requeues_as_transient(store, monkeypatch, workdir):
    monkeypatch.setattr(submit_module, "EVIDENCE", workdir / "fba")
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(template_bytes()))
    fake = FakePage(cost_row(), readback_row("13.00"))
    fake.network_error = "report"
    ctx = make_ctx(store, fake)
    with pytest.raises(Transient) as caught:
        asyncio.run(run_module.run(ctx.item, ctx))
    assert "NETWORK" in str(caught.value) and "fnskuReportForBulkUpdate" in str(caught.value)
    assert ctx.submitted is False
    assert store.one("SELECT count(*) AS n FROM fba_cost_batch")["n"] == 0
    assert store.one("SELECT count(*) AS n FROM fba_cost_attempt")["n"] == 0


def test_submit_network_after_mark_submitted_stays_unknown(store, monkeypatch, workdir):
    monkeypatch.setattr(submit_module, "EVIDENCE", workdir / "fba")
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(template_bytes()))
    fake = FakePage(cost_row(), readback_row("13.00"))
    fake.network_error = "upload"
    ctx = make_ctx(store, fake)
    with pytest.raises(Transient) as caught:
        asyncio.run(run_module.run(ctx.item, ctx))
    assert "网络失败" in str(caught.value) and "CDPNetworkError" in str(caught.value)
    assert ctx.submitted is True           # 请求可能已到服务端：不重试，交 runner 判需人工
    assert store.one("SELECT status FROM fba_cost_batch")["status"] == "UNKNOWN"
    assert store.one("SELECT state FROM fba_cost_candidate")["state"] == "UNKNOWN"


def test_read_scripts_use_readonly_and_write_scripts_do_not(store, monkeypatch, workdir):
    monkeypatch.setattr(submit_module, "EVIDENCE", workdir / "fba")
    monkeypatch.setattr(run_module, "_client", lambda ctx: FakeErp(template_bytes()))
    fake = FakePage(cost_row(), readback_row("13.00"))
    ctx = make_ctx(store, fake)
    flags = []
    original = ctx.tool

    async def tool(name, *, readonly, **params):
        flags.append((readonly, params.get("expression", "")))
        return await original(name, readonly=readonly, **params)

    ctx.tool = tool
    result = asyncio.run(run_module.run(ctx.item, ctx))
    assert isinstance(result, Succeeded), getattr(result, "reason", result)
    summary = [flag for flag, expression in flags
               if "cost-management/inventoryCostSummary" in expression
               and "pageNumber" in expression]
    assert summary and all(flag is True for flag in summary)
    report = [flag for flag, expression in flags if "fnskuReportForBulkUpdate" in expression]
    assert report == [False]
    upload = [flag for flag, expression in flags
              if "getPresignedS3UrlForBulkUpdate" in expression]
    assert upload == [False]
    stage = [flag for flag, expression in flags
             if "window.__fbaUpload=window.__fbaUpload" in expression
             or "TRANSFER_OFFSET_MISMATCH" in expression]
    assert stage and all(flag is False for flag in stage)
    readback = [flag for flag, expression in flags if "const wanted" in expression]
    assert readback and all(flag is True for flag in readback)
