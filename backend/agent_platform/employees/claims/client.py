"""收货短缺索赔的 ERP 接口：收件箱分页、材料读取、Case 回填、跟进记录。

契约来自旧系统 ShipmentClaimErpClient：应用凭据走 X-App-Id / X-App-Secret；
所有编号按字符串保存，缺值不补 0，游标必须严格递增。
"""
from urllib.parse import urlsplit

from ...tools.effiseller import build_client

PENDING = "/api/open/erp/system/claim-difference/shipment-automation/pending"
MATERIALS = "/api/open/erp/system/claim-difference/shipment-automation/materials"
CALLBACK = "/api/open/erp/system/claim-difference/shipment-claim"
CASES = "/api/open/erp/system/claim-difference/cases"
FOLLOWUP = "/api/open/erp/system/claim-difference/shipment-automation/follow-up"
STATUSES = {"NOT_SUBMITTED", "SUBMITTED_PENDING", "REIMBURSEMENT_INITIATED",
            "REIMBURSED", "DENIED", "CASE_CLOSED_NO_REPLY", "NO_ACTION_REQUIRED"}
ID_FIELDS = ("sourceClaimId", "shipmentDbId", "sid", "amazonSid",
             "shippedQuantity", "receivedQuantity", "shortageQuantity", "surplusQuantity")
TEXT_FIELDS = ("shipmentId", "storeName", "country", "quantitySource")


def build(manager):
    """每次调用重新读取「配置 → 工具」里的智易飞凭据，保存后立即生效。"""
    return build_client(manager)


def _data(response):
    body = response.get("body")
    if not isinstance(body, dict):
        raise RuntimeError(f"ERP 返回不是对象：{str(body)[:300]}")
    code = body.get("code")
    if code != 0:
        raise RuntimeError(f"ERP 接口失败（code={code}）：{str(body.get('message') or body)[:300]}")
    data = body.get("data")
    return data if isinstance(data, dict) else {}


def _id(value, signed=False):
    text = str(value or "")
    ok = text[1:].isdigit() if signed and text.startswith("-") else text.isdigit()
    if not ok or not 1 <= len(text.lstrip("-")) <= 30:
        raise ValueError(f"ERP 编号无效：{text or '空'}")
    return text


def pending(client, after_id="0", limit=200):
    """读取一页待处理来源；返回 (records, nextAfterId, hasMore)。"""
    data = _data(client.api("GET", f"{PENDING}?afterId={_id(after_id)}&limit={int(limit)}"))
    rows = data.get("records")
    has_more = data.get("hasMore")
    if not isinstance(rows, list) or len(rows) > limit or not isinstance(has_more, bool):
        raise RuntimeError("ERP 待处理列表结构异常")
    records, previous = [], int(after_id)
    for row in rows:
        source_id = _id(row.get("sourceClaimId"))
        if int(source_id) <= previous:
            raise RuntimeError("ERP 待处理列表游标不是递增的，本轮不登记")
        previous = int(source_id)
        shipment = str(row.get("shipmentId") or "")
        if not shipment.startswith("FBA") or len(shipment) < 9:
            raise RuntimeError(f"ERP 货件编号无效：{shipment or '空'}")
        record = {"sourceClaimId": source_id, "shipmentId": shipment}
        for key in ID_FIELDS[1:]:
            if key in row and row[key] is not None:
                record[key] = _id(row[key], signed=key == "amazonSid")
        for key in TEXT_FIELDS:
            if isinstance(row.get(key), str):
                record[key] = row[key]
        if isinstance(row.get("materialsUrl"), str) and isinstance(row.get("attachments"), list):
            record["materialsUrl"] = row["materialsUrl"]
            record["materialFiles"] = [
                {"type": str(file.get("type") or ""), "fileName": str(file.get("fileName") or ""),
                 "fileSize": str(file.get("fileSize") or ""), "downloadUrl": str(file.get("downloadUrl") or "")}
                for file in row["attachments"]]
        records.append(record)
    next_after = _id(data.get("nextAfterId")) if has_more else "0"
    if has_more and (not records or int(next_after) != previous):
        raise RuntimeError("ERP 待处理列表下一页游标与当前页不一致")
    return records, next_after, has_more


def materials(client, materials_url, base_url):
    """读取材料正文：相对路径按智易飞部署地址补全，绝对地址必须同源。

    待处理列表返回的是 ``/api/open/...`` 这种相对地址，不能拿它和部署地址的
    scheme/netloc 直接比较；只有带主机名的地址才需要同源校验。
    """
    text = str(materials_url or "")
    target = urlsplit(text)
    if target.scheme or target.netloc:
        origin = urlsplit(base_url)
        if target.scheme != origin.scheme or target.netloc != origin.netloc:
            raise RuntimeError("材料地址与智易飞部署地址不同源，拒绝读取")
        path = target.path + (("?" + target.query) if target.query else "")
    elif text.startswith("/") and not text.startswith("//"):
        path = text
    else:
        raise RuntimeError(f"材料地址不是同源路径：{text[:120] or '空'}")
    return _data(client.api("GET", path))


def writeback(client, shipment_id, case_id, operator_name):
    """回填 Case ID：只有 HTTP 200 且 code=0 才算写回成功。"""
    if not shipment_id.startswith("FBA"):
        raise ValueError("货件编号无效")
    if not str(case_id).isdigit():
        raise ValueError("Case 编号必须是纯数字")
    if not operator_name or len(operator_name) > 100:
        raise ValueError("回填操作人必须为 1–100 字")
    return _data(client.api("PUT", CALLBACK,
                            {"shipmentId": shipment_id, "caseId": str(case_id),
                             "operatorName": operator_name}))


def followup(client, method, case_record_id=None, body=None):
    path = CASES + ("" if case_record_id is None else f"/{_id(case_record_id)}")
    return _data(client.api(method, path, body))


def followup_status(client, body):
    """按契约回传七态跟进：/shipment-automation/follow-up。"""
    if not str(body.get("sourceClaimId") or "").strip().isdigit():
        raise ValueError("sourceClaimId 必须是正整数业务 ID")
    if body.get("status") not in STATUSES:
        raise ValueError(f"未知索赔状态：{body.get('status')}")
    return _data(client.api("POST", FOLLOWUP, body))
