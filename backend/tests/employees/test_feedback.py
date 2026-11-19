"""feedback 员工契约测试：pull 返回 Item，run 覆盖成功/Failed/NeedsReview/WindowNotReady。"""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from agent_platform.database import Store
from agent_platform.employees.feedback import classify as classify_module
from agent_platform.employees.feedback import pull as pull_module
from agent_platform.employees.feedback import run as run_module
from agent_platform.framework.ctx import Ctx
from agent_platform.framework.results import Failed, Item, NeedsReview, Succeeded, WindowNotReady

SHANGHAI = timezone(timedelta(hours=8))
MARKET = "ATVPDKIKX0DER"
STATE = {"host": "sellercentral.amazon.com", "loginHref": "https://sellercentral.amazon.com/",
         "gate": "LOGGED_IN", "countryText": "美国", "title": "Seller Central"}
CONTEXT = json.dumps({"marketplaceId": MARKET, "merchantId": "m-1", "language": "zh_CN"})
FEEDBACK = json.dumps({"feedbackId": "fb-1", "rating": 1, "text": "商品有瑕疵"})


def _row():
    today = datetime.now(SHANGHAI).strftime("%Y-%m-%d")
    return {"feedbackDate": today, "rating": 2, "amazonOrderId": "123-1234567-1234567",
            "comments": "商品有瑕疵", "sid": "1001", "storeName": "测试店",
            "marketplaceId": MARKET, "id": "ext-1"}


class FakeTool:
    """按工具名和页面脚本内容返回固定结果；不连接任何真实外部服务。"""

    def __init__(self, holder, *, gate="LOGGED_IN", feedback_found=True, submit_status=200):
        self.holder = holder
        self.gate = gate
        self.feedback_found = feedback_found
        self.submit_status = submit_status
        self.submitted = False
        self.calls = []

    async def __call__(self, name, **params):
        self.calls.append((name, params))
        if name == "codex":
            return {"stdout": json.dumps([{"case_id": 1, "reason": "product_review",
                                           "confidence": 0.9}])}
        if name == "api.request":
            if params.get("path") == pull_module.QUERY:
                return {"status": 200, "body": {"code": 0, "data": {"total": 1, "list": [_row()]}}}
            return {"status": 200, "body": {"code": 0}}
        if name == "browser.read":
            return {**STATE, "gate": self.gate}
        if name == "browser.goto":
            return {**STATE, "gate": self.gate}
        if name == "browser.home":
            return "https://sellercentral.amazon.com/"
        if name == "browser.screenshot":
            return {"path": "data/evidence/test.png"}
        if name == "browser.evaluate":
            expression = params.get("expression") or ""
            if "dropdown-account-switcher-header-label-regional" in expression:
                return {**STATE, "gate": self.gate}
            if "pageNumber=" in expression:
                return FEEDBACK if self.feedback_found else "{}"
            if "/removal" in expression:
                if "method: 'POST'" in expression:
                    assert self.holder["ctx"].submitted is True
                    self.submitted = True
                    body = "ok" if 200 <= self.submit_status < 300 else "denied"
                    return json.dumps({"status": self.submit_status, "body": body})
                if not self.submitted:
                    return json.dumps({"outputState": "ELIGIBLE", "caseId": "0"})
                return json.dumps({"outputState": "REMOVED", "caseId": "123"})
            if "/fbmapi/v1/metadata" in expression:
                return CONTEXT
            return json.dumps({})
        if name in {"browser.click", "browser.click_point", "browser.real_click"}:
            return {}
        raise AssertionError(f"未预期的工具调用：{name}")


@pytest.fixture
def store():
    instance = Store(":memory:")
    try:
        yield instance
    finally:
        instance.close()


def _ctx(store, holder, tool):
    services = SimpleNamespace(store=store, connections=None,
                               timing=SimpleNamespace(read=lambda: {"login_wait_seconds": 1}))
    ctx = Ctx.for_test(sleep=lambda seconds: asyncio.sleep(0), tool=tool,
                       services=services, shop_id="shop-1")
    holder["ctx"] = ctx
    return ctx


def _case(store):
    from agent_platform.employees.feedback import repository
    from agent_platform.employees.feedback.cases import inspect_row
    record, reason = inspect_row(_row())
    assert record is not None, reason
    case_id = repository.insert_case(store, record, datetime.now(SHANGHAI).timestamp())
    return case_id, repository.by_id(store, case_id)


def test_pull_returns_item_and_writes_case(store):
    holder = {}
    fake = FakeTool(holder)
    ctx = _ctx(store, holder, fake)

    items = asyncio.run(pull_module.pull(ctx))

    assert len(items) == 1
    assert isinstance(items[0], Item)
    assert items[0].business_key == f"1001:{MARKET}:123-1234567-1234567"
    assert items[0].sid == "1001"
    assert items[0].payload["case_id"].isdigit()
    case = store.one("SELECT * FROM feedback_case WHERE id=?", (int(items[0].payload["case_id"]),))
    assert case["order_id"] == "123-1234567-1234567"
    assert case["status"] == "NEW"


def test_run_success_submits_then_reports(store):
    holder = {}
    fake = FakeTool(holder)
    ctx = _ctx(store, holder, fake)
    case_id, _case_row = _case(store)

    result = asyncio.run(run_module.run(Item("k", "1001", {"case_id": str(case_id)}), ctx))

    assert isinstance(result, Succeeded)
    assert "Case 123" in result.evidence
    assert fake.submitted is True
    saved = store.one("SELECT status,step,evidence FROM feedback_case WHERE id=?", (case_id,))
    assert saved["status"] == "REMOVED"
    assert saved["step"] == "DONE"
    assert store.one("SELECT id FROM feedback_case_run WHERE case_id=?", (case_id,))


def test_run_feedback_not_found_is_failed(store):
    holder = {}
    fake = FakeTool(holder, feedback_found=False)
    ctx = _ctx(store, holder, fake)
    case_id, _case_row = _case(store)

    result = asyncio.run(run_module.run(Item("k", "1001", {"case_id": str(case_id)}), ctx))

    assert isinstance(result, Failed)
    assert "没有订单" in result.reason
    assert store.one("SELECT status FROM feedback_case WHERE id=?", (case_id,))["status"] == "FAILED"


def test_run_submit_rejected_is_needs_review(store):
    holder = {}
    fake = FakeTool(holder, submit_status=400)
    ctx = _ctx(store, holder, fake)
    case_id, _case_row = _case(store)

    result = asyncio.run(run_module.run(Item("k", "1001", {"case_id": str(case_id)}), ctx))

    assert isinstance(result, NeedsReview)
    assert "HTTP 400" in result.reason
    assert fake.submitted is True
    assert store.one("SELECT status FROM feedback_case WHERE id=?",
                     (case_id,))["status"] == "NEEDS_REVIEW"


def test_run_login_gate_is_window_not_ready(store):
    holder = {}
    fake = FakeTool(holder, gate="BLOCKED")
    ctx = _ctx(store, holder, fake)
    case_id, _case_row = _case(store)

    with pytest.raises(WindowNotReady):
        asyncio.run(run_module.run(Item("k", "1001", {"case_id": str(case_id)}), ctx))


def test_classify_bad_json_raises(store):
    for stdout in ("[not json]", "codex 没有输出 JSON 数组"):
        async def bad_codex(name, **params):
            assert name == "codex"
            return {"stdout": stdout}

        ctx = Ctx.for_test(sleep=lambda seconds: asyncio.sleep(0), tool=bad_codex,
                           services=SimpleNamespace(store=store, connections=None))
        with pytest.raises(RuntimeError, match="codex 分类结果不是合法 JSON"):
            asyncio.run(classify_module.classify(
                ctx, [{"id": 1, "rating": 2, "comment": "商品有瑕疵"}]))
