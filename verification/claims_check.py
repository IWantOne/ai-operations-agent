"""离线校验索赔数字员工：任务登记、收件箱同步、核验规则、Case 回填。不联网、不写正式库。

用法：python verification/claims_check.py
"""
import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.application import build_application
from agent_platform.connectors.effiseller import ErpError
from agent_platform.database import Store
from agent_platform.employees import load_employee_tasks
from agent_platform.employees.claims import check, client, materials, repository, rules
from agent_platform.employees.claims.actions import retry as retry_action
from agent_platform.employees.claims.detail import detail as claim_detail
from agent_platform.resources import directory
from agent_platform.tasks.details import validate as validate_detail

SHIPMENT = "FBA15M55WHHZ"


class Ctx:
    def __init__(self, inputs=None):
        self.input, self.logs, self.id = inputs or {}, [], 42

    def log(self, action, content):
        self.logs.append((action, content))


def record(claim_id, shortage="1"):
    return {"sourceClaimId": claim_id, "shipmentId": SHIPMENT, "shipmentDbId": "900" + claim_id,
            "sid": "376", "amazonSid": "-12", "country": "美国", "storeName": "BG账号-UK",
            "shippedQuantity": "27", "receivedQuantity": str(27 - int(shortage)),
            "shortageQuantity": shortage, "quantitySource": "AMAZON_VERIFIED"}


class FakeErp:
    def __init__(self):
        self.calls, self.reject = [], False

    def api(self, method, path, body=None):
        self.calls.append((method, path, body))
        if "shipment-automation/pending" in path:
            after = int(path.split("afterId=")[1].split("&")[0])
            if after == 0:
                return {"status": 200, "body": {"code": 0, "data": {
                    "records": [record("1"), record("2")], "nextAfterId": "2", "hasMore": True}}}
            return {"status": 200, "body": {"code": 0, "data": {
                "records": [record("3")], "nextAfterId": "0", "hasMore": False}}}
        if method == "PUT" and "shipment-claim" in path:
            if self.reject:
                raise ErpError("拒绝", status=400, body={"code": "REJECTED"})
            return {"status": 200, "body": {"code": 0, "data": {}}}
        return {"status": 200, "body": {"code": 0, "data": {}}}


def run(manager, handler, inputs=None, ctx=None):
    return asyncio.run(manager.jobs[handler].run(ctx or Ctx(inputs)))


class BlockedCtx(Ctx):
    async def window_for(self, sid):
        raise RuntimeError("店铺窗口已在运行，归属未经工作台确认，拒绝接管")

    async def step_window(self, sid):
        return await self.window_for(sid)


def page_result(**overrides):
    result = {
        "identity": {"merchantId": "m-1", "marketplaceId": "ATVPDKIKX0DER", "site": "US",
                     "origin": "https://sellercentral.amazon.com"},
        "eligibility": {"shipmentId": SHIPMENT, "eligible": True, "hasDiscrepancy": True,
                        "wmsrAllowed": True, "inquiry": {"inquiryStatus": "OPEN", "caseId": None}},
        "items": [{"merchantSKU": "SKU-1", "fnsku": "F1", "asin": "B0X",
                   "expectedQuantity": 27, "totalLocatedQuantity": 26,
                   "totalDiscrepancyQuantity": -1, "eligibleForResearch": True, "caseId": None}],
        "total": 1,
    }
    result.update(overrides)
    return result


def claim(**overrides):
    values = {"id": 1, "source_claim_id": "1", "shipment_id": SHIPMENT, "site": "US",
              "marketplace_id": "", "merchant_id": "", "shortage_quantity": 1, "case_id": ""}
    values.update(overrides)
    return values


def main():
    store = Store(":memory:")
    manager, _ = build_application(store, None)
    load_employee_tasks(manager)
    tasks = store.all("SELECT handler FROM task_info WHERE employee_key='claims'")
    assert {row["handler"] for row in tasks} == {"claims.pull", "claims.process"}, tasks
    assert {"claims.process", "claims.pull"} <= set(manager.details)
    assert manager.details["claims.process"].kind == "cases"
    assert manager.details["claims.pull"].kind == "runs"

    erp = FakeErp()
    client.build = lambda _manager: erp
    result = run(manager, "claims.pull")
    assert result == {"pages": 2, "added": 3, "updated": 0, "unchanged": 0}, result
    assert run(manager, "claims.pull")["added"] == 0
    saved = store.one("SELECT status,step,shortage_quantity,site FROM claim_case WHERE source_claim_id='1'")
    assert saved == {"status": "NOT_SUBMITTED", "step": "INBOX",
                     "shortage_quantity": 1, "site": "US"}, saved

    # 核验受阻也要留下批次：每条索赔一行 claim_case_run，带执行号和原因。
    result = run(manager, "claims.check", ctx=BlockedCtx())
    assert result == {"checked": 3, "verified": 0, "blocked": 3, "adopted": 0}, result
    blocked_runs = store.all(
        "SELECT claim_id,execution_id,step,reason FROM claim_case_run WHERE step='BLOCKED'")
    assert len(blocked_runs) == 3, blocked_runs
    assert {run["execution_id"] for run in blocked_runs} == {42}, blocked_runs
    assert all("窗口已在运行" in run["reason"] for run in blocked_runs), blocked_runs

    # 受阻可恢复：同一批按配置间隔自动重试，永久原因不自动重试，人工可重新排队。
    assert rules.retryable("核验失败：登录态失效，需要人工登录")
    assert not rules.retryable("申请店铺窗口失败：店铺 sid=376 没有绑定紫鸟账号")
    assert not rules.retryable("申请店铺窗口失败：店铺 sid=556 的账号前缀匹配到多个紫鸟店铺")
    store.update("claim_case", 1, updated_at=0)
    assert run(manager, "claims.check", ctx=BlockedCtx())["checked"] == 1
    assert run(manager, "claims.check", ctx=BlockedCtx({"claim_id": 2}))["checked"] == 1
    repository.requeue(manager, 3)
    assert store.one("SELECT status,step,reason FROM claim_case WHERE id=3") == \
        {"status": "NOT_SUBMITTED", "step": "INBOX", "reason": ""}

    # 材料地址：相对路径按部署地址补全；绝对地址必须同源；裸相对和跨源拒绝。
    class MaterialsErp:
        def __init__(self):
            self.paths = []

        def api(self, method, path):
            self.paths.append((method, path))
            return {"status": 200, "body": {"code": 0, "data": {
                "sourceClaimId": "1", "shipmentId": SHIPMENT, "attachments": [], "appealCopies": []}}}

    materials_erp = MaterialsErp()
    base = "https://erp.example.com"
    rel = "/api/open/erp/system/claim-difference/shipment-automation/materials?shipmentId=X"
    assert client.materials(materials_erp, rel, base)["sourceClaimId"] == "1"
    assert client.materials(materials_erp, base + rel, base)["sourceClaimId"] == "1"
    assert materials_erp.paths[0] == ("GET", rel)
    for bad, message in ((base.replace("erp", "evil") + rel, "不同源"),
                         ("//evil.example.com" + rel, "不同源"),
                         ("api/open/x", "同源路径")):
        try:
            client.materials(materials_erp, bad, base)
            raise AssertionError(f"未拒绝材料地址：{bad}")
        except RuntimeError as exc:
            assert message in str(exc), (bad, str(exc))

    # 卖家中心标签停留在 .co.uk 但所选站点是 DE 时，用实际域名读页面，不按站点反推。
    assert check.page_origin({"host": "sellercentral.amazon.co.uk"}, "DE") == \
        "https://sellercentral.amazon.co.uk"
    assert check.page_origin({}, "DE") == "https://sellercentral.amazon.de"

    # sid → browserId：正数查 store_binding，负数经 sid_link 转正；命中结果必须在紫鸟当前账号里。
    class DirStore:
        def __init__(self, bindings, links, shops):
            self.bindings, self.links, self.shops = dict(bindings), dict(links), dict(shops)

        def one(self, sql, params=()):
            key = str(params[0])
            if "store_binding" in sql:
                value = self.bindings.get(key)
                return {"browser_id": value} if value else None
            if "sid_link" in sql:
                value = self.links.get(key)
                return {"positive_sid": value} if value else None
            if "store_info" in sql:
                return {"1": 1} if key in self.shops else None
            return None

    shops = {"26918318298524": "YIHANG子账号-UK", "27346594397085": "yihang子账号-US"}
    dir_store = DirStore({"556": "27346594397085"}, {"-7801": "556"}, shops)
    assert directory.account_for(dir_store, "556") == "27346594397085"
    assert directory.account_for(dir_store, "-7801") == "27346594397085"
    # 沃尔玛这类没有领星 sid 的店铺，负数 sid 直接绑在 store_binding 里。
    direct = DirStore({"-900001": "26918318298524"}, {}, shops)
    assert directory.account_for(direct, "-900001") == "26918318298524"
    for bad_store, bad_sid, message in (
            (dir_store, "9002", "没有绑定"),
            (dir_store, "-9999", "没有绑定"),
            (DirStore({"556": "26880904166607"}, {}, shops), "556", "已不在紫鸟店铺列表"),
            (dir_store, "", "为空")):
        try:
            directory.account_for(bad_store, bad_sid)
            raise AssertionError(f"sid={bad_sid!r} 应报错")
        except ValueError as exc:
            assert message in str(exc), (bad_sid, str(exc))

    # 材料下载：装箱单跳过，Proforma Invoice 映射为 INVOICE，保存字节数与哈希。
    class FetchErp:
        def api(self, method, path):
            return {"status": 200, "body": {"code": 0, "data": {
                "sourceClaimId": "1", "shipmentId": SHIPMENT,
                "attachments": [
                    {"fileName": "PackingList_X.pdf", "type": "PACKING_LIST",
                     "fileSize": "8", "downloadUrl": "/packing-list"},
                    {"fileName": "ProformaInvoice_X.pdf", "type": "PROFORMA_INVOICE",
                     "fileSize": "8", "downloadUrl": "/proforma-invoice"}],
                "appealCopies": [{"templateId": "default-items", "missingVariables": [],
                                  "content": "收到数量少于发货数量，申请调查。"}]}}}

        def download(self, path, timeout=None):
            return {"body": b"%PDF-1.4"}

    class FetchTiming:
        def read(self):
            return {"erp_timeout_seconds": 5}

    class FetchManager:
        timing_settings = FetchTiming()

    folder = Path(".tmp-probe/claims-fetch")
    folder.mkdir(parents=True, exist_ok=True)
    try:
        text, files, problem = materials.fetch(
            FetchManager(), FetchErp(),
            {"source_claim_id": "1", "shipment_id": SHIPMENT, "materials_url": "/api/open/x"},
            "https://erp.example.com", folder)
        assert problem == "", problem
        assert text.startswith("收到数量"), text
        assert [item["name"] for item in files] == ["ProformaInvoice_X.pdf"], files
        assert files[0]["proof_type"] == "INVOICE"
        assert files[0]["size"] == 8 and len(files[0]["sha256"]) == 64
    finally:
        for name in ("ProformaInvoice_X.pdf", "PackingList_X.pdf"):
            (folder / name).unlink(missing_ok=True)

    # 页面事实与来源比对：通过；短缺合计不一致时拒绝。
    assert check.verify(claim(), page_result()) == ""
    assert "不一致" in check.verify(claim(shortage_quantity=2), page_result())
    assert "已有 Case" in check.verify(claim(), page_result(
        eligibility={"shipmentId": SHIPMENT, "eligible": True, "hasDiscrepancy": True,
                     "wmsrAllowed": True, "inquiry": {"inquiryStatus": "OPEN", "caseId": "123456"}}))
    # 人工已开案且差异已消除时，先按“已有 Case”沿用，不报“没有差异”。
    assert check.verify(claim(), page_result(
        eligibility={"shipmentId": SHIPMENT, "eligible": False, "hasDiscrepancy": False,
                     "wmsrAllowed": False,
                     "inquiry": {"inquiryStatus": "ANSWERED", "caseId": "23254226501"}})) == \
        "该货件已有 Case 23254226501"

    # 来源数量与材料规则。
    assert rules.quantity_problem({"shippedQuantity": "27", "receivedQuantity": "26",
                                   "shortageQuantity": "1"}) == ""
    assert "不一致" in rules.quantity_problem({"shippedQuantity": "27", "receivedQuantity": "25",
                                              "shortageQuantity": "1"})
    assert rules.attachment_problem("proof.pdf", 8, b"%PDF-1.4") == ""
    assert "文件头" in rules.attachment_problem("proof.pdf", 5, b"XXXXX")
    assert "5 MB" in rules.attachment_problem("proof.pdf", rules.MAX_ATTACHMENT + 1,
                                              b"%PDF")
    # 来源证明类型映射：Proforma Invoice 走 INVOICE，装箱单不进入上传。
    assert rules.proof_type("PROFORMA_INVOICE") == "INVOICE"
    assert rules.proof_type("POD") == "POD"
    assert rules.proof_type("PACKING_LIST") == ""

    # Case 回填：写回 Case 后回传 SUBMITTED_PENDING；拒赔回传 NO_ACTION_REQUIRED。
    for claim_id, case_id in (("1", "111111"), ("2", "222222")):
        store.update("claim_case",
                     store.one("SELECT id FROM claim_case WHERE source_claim_id=?", (claim_id,))["id"],
                     step="SUBMITTED", status="SUBMITTED_PENDING", case_id=case_id)
    result = run(manager, "claims.report")
    assert result["written"] == 2 and result["acknowledged"] == 2, result
    assert store.all("SELECT status FROM claim_case WHERE status='SUBMITTED_PENDING'"), "回填状态未落库"
    assert any(call[0] == "PUT" and call[2]["caseId"] == "111111" for call in erp.calls), erp.calls
    runs = store.all("SELECT claim_id,execution_id,step,reason FROM claim_case_run ORDER BY id")
    assert runs and {run["execution_id"] for run in runs} == {42}, runs
    assert {run["step"] for run in runs} >= {"BLOCKED", "SUBMITTED"}, runs
    detail = claim_detail(manager, store.one(
        "SELECT id FROM task_info WHERE handler='claims.process'"))
    assert detail["rows"] and any(row["runs"] for row in detail["rows"]), detail
    validate_detail(detail, "cases")
    assert detail["status"]["key"] == "status" and detail["run_status"]["key"] == "status"
    assert set(detail["status"]["labels"]) == {"PENDING", "DONE", "NEEDS_REVIEW"}, detail["status"]["labels"]
    assert {row["status"] for row in detail["rows"]} <= {"PENDING", "DONE", "NEEDS_REVIEW"}, detail["rows"]

    # 拒赔：没有 Case，回传 NO_ACTION_REQUIRED 后业务状态与阶段一起收口。
    reject_id = store.one("SELECT id FROM claim_case WHERE source_claim_id='3'")["id"]
    store.update("claim_case", reject_id, step="BLOCKED", status="NOT_SUBMITTED", case_id="",
                 reason="亚马逊标记该货件不符合调查资格", erp_status="")
    result = run(manager, "claims.report")
    assert result["rejected"] == 1, result
    saved = store.one("SELECT status,step,erp_status FROM claim_case WHERE id=?", (reject_id,))
    assert saved == {"status": "NO_ACTION_REQUIRED", "step": "CLOSED",
                     "erp_status": "NO_ACTION_REQUIRED"}, saved

    # 写回失败不改业务状态：业务仍是已提交待回复，下一轮从「未写回」重试。
    erp.reject = True
    fail_id = store.one("SELECT id FROM claim_case WHERE source_claim_id='2'")["id"]
    store.update("claim_case", fail_id, status="SUBMITTED_PENDING", case_id="222222",
                 erp_written_at=None, erp_status="")
    result = run(manager, "claims.report")
    assert result["failed"] == 1, result
    saved = store.one("SELECT status,erp_written_at,erp_status FROM claim_case WHERE id=?", (fail_id,))
    assert saved["status"] == "SUBMITTED_PENDING" and saved["erp_written_at"] is None, saved

    # 重新排队由员工自己登记与执行，接口层不再按员工写死分支。
    assert "retry_claim" in manager.actions
    check_task = store.one("SELECT id FROM task_info WHERE handler='claims.process'")
    store.update("claim_case", reject_id, step="BLOCKED", reason="店铺没有完成登录")
    request = retry_action(manager, {"id": reject_id, "task_id": check_task["id"],
                                     "operation_key": "retry-1"})
    assert request["request_id"], request
    assert store.one("SELECT step,reason FROM claim_case WHERE id=?", (reject_id,)) == \
        {"step": "INBOX", "reason": ""}

    store.close()
    print("索赔数字员工校验通过：任务登记、收件箱同步、核验规则、Case 回填")


if __name__ == "__main__":
    main()
