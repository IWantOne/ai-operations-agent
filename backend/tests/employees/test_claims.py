"""索赔员工迁移验收：pull 返回 Item、run 三步、失败/待人工/续跑。"""
import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from agent_platform.database import Store
from agent_platform.employees.claims import client as claims_client
from agent_platform.employees.claims import check as claims_check
from agent_platform.employees.claims import page, repository
from agent_platform.employees.claims import submit as claims_submit
from agent_platform.employees.claims.pull import pull
from agent_platform.employees.claims.run import run
from agent_platform.framework.ctx import Ctx
from agent_platform.framework.results import Failed, Item, NeedsReview, Succeeded

SHIPMENT = "FBA15M55WHHZ"
CONTENT = b"%PDF-1.4 claim material"
SHA = hashlib.sha256(CONTENT).hexdigest()
FILE_ROW = {"name": "invoice.pdf", "proof_type": "INVOICE", "media_type": "application/pdf",
            "size": len(CONTENT), "sha256": SHA, "path": "C:/unused/invoice.pdf"}


class FakeTiming:
    def read(self):
        return {"login_wait_seconds": 1, "erp_timeout_seconds": 5}


class FakeIntegrations:
    def read(self, provider):
        assert provider == "effiseller"
        return {"base_url": "https://erp.example", "app_id": "id", "app_secret": "secret"}


@pytest.fixture
def db():
    store = Store(":memory:")
    try:
        yield store
    finally:
        store.close()


def seed(db, **changes):
    values = {
        "source_claim_id": "1001", "shipment_id": SHIPMENT, "shipment_db_id": "9001001",
        "sid": "376", "amazon_sid": "-12", "country": "美国", "site": "US",
        "store_name": "店铺", "quantity_source": "AMAZON_VERIFIED",
        "shipped_quantity": 27, "received_quantity": 26, "shortage_quantity": 1,
        "materials_url": "/materials/1001", "material_files": "[]",
        "status": "NOT_SUBMITTED", "step": "INBOX", "reason": "", "case_id": "",
        "inquiry_status": "", "claim_text": "", "operator_name": "", "erp_status": "",
        "erp_written_at": None, "evidence": "", "created_at": 1.0, "updated_at": 1.0,
    }
    values.update(changes)
    return db.insert("claim_case", values)


async def _sleep(_):
    return None


def context(db, *, progress=None, tool=None):
    return Ctx.for_test(sleep=_sleep,
                        tool=tool or (lambda name, **params: None),
                        services=SimpleNamespace(store=db, timing=FakeTiming(),
                                                 integrations=FakeIntegrations()),
                        shop_id="shop-1", progress=progress, already_borrowed=True)


def read_result(case_id=None):
    return {"identity": {"site": "US", "marketplaceId": "M1", "merchantId": "N1"},
            "eligibility": {"shipmentId": SHIPMENT, "inquiry": {
                "inquiryStatus": "OPEN", "caseId": case_id},
                "eligible": True, "hasDiscrepancy": True, "wmsrAllowed": True},
            "items": [{"totalDiscrepancyQuantity": -1, "eligibleForResearch": True}]}


def make_tool(holder, *, case_id="12345"):
    async def tool(name, **params):
        assert name == "browser.evaluate"
        assert params["shop_id"] == "shop-1"
        expression = params["expression"]
        if "merchantMarketplace" in expression:
            return json.dumps(read_result())
        if "SUBMIT_CONTROL_CHANGED" in expression:
            holder["submitted_before_click"] = holder["ctx"].submitted
            return json.dumps({"clicked": True})
        if "submit-request-button" in expression and "disabled" in expression:
            return json.dumps({"url": "https://sellercentral.amazon.com/",
                               "hosts": 1, "disabled": False})
        if "READBACK_FAILED" in expression:
            return json.dumps({"inquiryStatus": "OPEN", "caseId": case_id,
                               "inquiryText": "申诉文案"})
        if "__claimFiles" in expression:
            return json.dumps({"staged": True})
        if "DRAFT_WRITE_REJECTED" in expression:
            return json.dumps({"receipt": {}, "inquiry": {"inquiryStatus": "OPEN", "caseId": None},
                               "requirements": {}, "finalSubmissionAttempted": False})
        raise AssertionError(f"未预期的页面脚本：{expression[:80]}")
    return tool


def test_pull_returns_item(db, monkeypatch):
    async def fake_pending(ctx, erp, after_id="0", limit=200):
        return [{"sourceClaimId": "1001", "shipmentId": SHIPMENT, "sid": "376",
                 "country": "美国", "storeName": "店铺",
                 "shippedQuantity": "27", "receivedQuantity": "26", "shortageQuantity": "1",
                 "materialsUrl": "/materials/1001"}], "0", False
    monkeypatch.setattr(claims_client, "pending", fake_pending)
    items = asyncio.run(pull(context(db)))
    assert len(items) == 1
    case = repository.by_source(db, "1001")
    assert items[0] == Item(business_key="1001", sid="376",
                            payload={"claim_id": str(case["id"])})
    assert case["step"] == "INBOX"


def test_run_success_three_steps_and_submit_flag(db, monkeypatch):
    claim_id = seed(db)
    holder = {}

    async def fake_prepare(ctx, marketplace_id, timeout):
        holder["prepare"] = (marketplace_id, timeout)
        return {"gate": "LOGGED_IN", "host": "sellercentral.amazon.com"}, "US"

    async def fake_fetch(ctx, erp, claim, base_url, folder=None):
        holder["base_url"] = base_url
        return "申诉文案", [FILE_ROW], ""

    def fake_files(store, claim):
        return [{"name": "invoice.pdf", "proofType": "INVOICE",
                 "mediaType": "application/pdf", "bytes": len(CONTENT),
                 "sha256": SHA, "content": CONTENT}]

    async def fake_writeback(ctx, erp, shipment_id, case_id, operator):
        holder["writeback"] = (shipment_id, case_id, operator)

    async def fake_followup(ctx, erp, body):
        holder["followup"] = body
        return {"latestStatus": "SUBMITTED_PENDING"}

    monkeypatch.setattr(claims_check.market, "prepare", fake_prepare)
    monkeypatch.setattr(claims_check.materials, "fetch", fake_fetch)
    monkeypatch.setattr(claims_submit, "_files", fake_files)
    monkeypatch.setattr(claims_client, "writeback", fake_writeback)
    monkeypatch.setattr(claims_client, "followup_status", fake_followup)

    ctx = context(db, tool=make_tool(holder))
    holder["ctx"] = ctx
    result = asyncio.run(run(Item("1001", "376", {"claim_id": str(claim_id)}), ctx))
    assert isinstance(result, Succeeded) and "Case ID 12345" in result.evidence
    assert holder["prepare"] == ("ATVPDKIKX0DER", 1)
    assert holder["base_url"] == "https://erp.example"
    assert holder["submitted_before_click"] is True
    assert holder["writeback"] == (SHIPMENT, "12345", "索赔数字员工")
    assert holder["followup"]["status"] == "SUBMITTED_PENDING"
    assert ctx.progress["stage"] == "reported" and ctx.submitted is True
    case = repository.by_id(db, claim_id)
    assert case["step"] == "SUBMITTED" and case["status"] == "SUBMITTED_PENDING"
    assert case["case_id"] == "12345" and case["erp_status"] == "SUBMITTED_PENDING"
    assert case["erp_written_at"] is not None


def test_run_quantity_problem_is_failed(db):
    claim_id = seed(db, shipped_quantity=27, received_quantity=27, shortage_quantity=0)

    async def tool(name, **params):
        raise AssertionError("数量不合格不应访问页面")

    ctx = context(db, tool=tool)
    result = asyncio.run(run(Item("1001", "376", {"claim_id": str(claim_id)}), ctx))
    assert isinstance(result, Failed)
    assert "来源短缺数量缺失或不大于 0" in result.reason
    assert "可稍后人工重跑" in result.reason
    assert repository.by_id(db, claim_id)["step"] == "BLOCKED"


def test_run_submit_readback_missing_is_needs_review(db, monkeypatch):
    claim_id = seed(db)
    holder = {}

    async def fake_prepare(ctx, marketplace_id, timeout):
        return {"gate": "LOGGED_IN", "host": "sellercentral.amazon.com"}, "US"

    async def fake_fetch(ctx, erp, claim, base_url, folder=None):
        return "申诉文案", [FILE_ROW], ""

    def fake_files(store, claim):
        return [{"name": "invoice.pdf", "proofType": "INVOICE",
                 "mediaType": "application/pdf", "bytes": len(CONTENT),
                 "sha256": SHA, "content": CONTENT}]

    monkeypatch.setattr(claims_check.market, "prepare", fake_prepare)
    monkeypatch.setattr(claims_check.materials, "fetch", fake_fetch)
    monkeypatch.setattr(claims_submit, "_files", fake_files)
    ctx = context(db, tool=make_tool(holder, case_id=None))
    holder["ctx"] = ctx
    result = asyncio.run(run(Item("1001", "376", {"claim_id": str(claim_id)}), ctx))
    assert isinstance(result, NeedsReview)
    assert "没有读到 Case 编号" in result.reason
    assert ctx.submitted is True
    assert repository.by_id(db, claim_id)["step"] == "SUBMISSION_UNKNOWN"


def test_run_resume_submitted_only_reports(db, monkeypatch):
    claim_id = seed(db, status="SUBMITTED_PENDING", step="SUBMITTED", case_id="999")
    holder = {}

    async def tool(name, **params):
        raise AssertionError("续跑已提交条目不应再访问页面")

    async def fake_writeback(ctx, erp, shipment_id, case_id, operator):
        holder["writeback"] = (shipment_id, case_id)

    async def fake_followup(ctx, erp, body):
        holder["followup"] = body
        return {"latestStatus": "SUBMITTED_PENDING"}

    monkeypatch.setattr(claims_client, "writeback", fake_writeback)
    monkeypatch.setattr(claims_client, "followup_status", fake_followup)
    ctx = context(db, progress={"stage": "submitted"}, tool=tool)
    result = asyncio.run(run(Item("1001", "376", {"claim_id": str(claim_id)}), ctx))
    assert isinstance(result, Succeeded) and "Case ID 999" in result.evidence
    assert holder["writeback"] == (SHIPMENT, "999")
    assert holder["followup"]["caseId"] == "999"
    assert ctx.progress["stage"] == "reported"
    assert repository.by_id(db, claim_id)["erp_status"] == "SUBMITTED_PENDING"
