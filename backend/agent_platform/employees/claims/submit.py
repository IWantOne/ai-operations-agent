"""索赔提交：在卖家中心写草稿、预览确认、点击提交并回读 Case。

只在核验通过（step=VERIFIED）后执行；写入前重新读一次页面，
身份/资格/短缺行有任何变化就退回受阻，不整批作废。
点最终提交前必须 mark_submitted，之后异常由框架判 NeedsReview。
"""
import base64
import hashlib
import json
from pathlib import Path

from . import page, repository
from .check import blocked, claim_of, evaluate, page_origin, prepare, verify
from ...framework.results import Failed, NeedsReview, Succeeded, WindowNotReady

CHUNK = 6000
CONFLICT_TOKENS = ("EXISTING_REASON_CONFLICT", "TEXT_READBACK_MISMATCH",
                   "SUBMIT_CONTROL_CHANGED", "DRAFT_WRITE_REJECTED",
                   "SHIPMENT_NOT_OPEN_FOR_DRAFT", "REASON_TARGET_NOT_FOUND",
                   "UNKNOWN_ACTION", "CSRF_MISSING")
DATA_TOKENS = ("FILE_NOT_STAGED", "FILE_HASH_MISMATCH", "INVALID_CLAIM_TEXT")
WINDOW_TOKENS = ("ORIGIN_MISMATCH", "IDENTITY_CHANGED",
                 "READ_FAILED_401", "READ_FAILED_403")


def _files(store, claim):
    files = []
    for row in repository.attachments(store, claim["id"]):
        path = Path(str(row["path"] or ""))
        if not path.is_file():
            raise RuntimeError(f"缺件不存在：{path}")
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if row["sha256"] and digest != row["sha256"]:
            raise RuntimeError(f"缺件内容与哈希不一致：{row['name']}")
        files.append({"name": row["name"], "proofType": row["proof_type"],
                      "mediaType": row["media_type"], "bytes": len(content),
                      "sha256": digest, "content": content})
    return files


async def _stage(ctx, files):
    for item in files:
        key = item["sha256"]
        await evaluate(ctx, page.STAGE_FILE.replace("__KEY__", json.dumps(key))
                       .replace("__CHUNK__", json.dumps("")), readonly=False)
        encoded = base64.b64encode(item["content"]).decode()
        for start in range(0, len(encoded), CHUNK):
            await evaluate(ctx, page.STAGE_FILE
                           .replace("__KEY__", json.dumps(key))
                           .replace("__CHUNK__", json.dumps(encoded[start:start + CHUNK])),
                           readonly=False)


async def submit(item, ctx):
    """给一条已核验的索赔上传材料并提交，返回 Case 编号。"""
    store = ctx.services.store
    claim = claim_of(store, item)
    if claim is None:
        return Failed("索赔台账不存在或条目缺少 claim_id")
    if claim["step"] == "SUBMITTED" and claim["case_id"]:
        return Succeeded(f"已有 Case {claim['case_id']}")
    if claim["step"] != "VERIFIED":
        return Failed("索赔未核验，不能提交")
    login_wait = ctx.services.timing.read()["login_wait_seconds"]
    state, problem = await prepare(ctx, claim, login_wait)
    if problem:
        return blocked(store, claim, problem)
    result = await evaluate(ctx, page.READ.replace(
        "__INPUT__", json.dumps({"origin": page_origin(state, claim["site"]),
                                 "shipmentId": claim["shipment_id"]})), readonly=True)
    problem = verify(claim, result)
    inquiry = (result.get("eligibility") or {}).get("inquiry") or {}
    case_id = str(inquiry.get("caseId") or "")
    if case_id and problem == f"该货件已有 Case {case_id}":
        # 人工已经开过案：不再重复提交，直接沿用并交给回填收口。
        repository.mark(store, claim["id"], "SUBMITTED", f"沿用亚马逊已有 Case {case_id}",
                        status="SUBMITTED_PENDING", case_id=case_id,
                        inquiry_status=str(inquiry.get("inquiryStatus") or ""))
        ctx.log("claim_adopted", {"claim": claim["source_claim_id"],
                                  "shipment": claim["shipment_id"], "caseId": case_id})
        return Succeeded(f"已有 Case {case_id}")
    if problem:
        return blocked(store, claim, problem)
    try:
        files = _files(store, claim)
    except RuntimeError as exc:
        return blocked(store, claim, str(exc))
    try:
        await _stage(ctx, files)
        for entry in files:
            await evaluate(ctx, page.WRITE.replace("__INPUT__", json.dumps({
                "shipmentId": claim["shipment_id"], "action": "upload",
                "file": {key: entry[key] for key in
                         ("name", "proofType", "mediaType", "bytes", "sha256")}})), readonly=False)
        for row in [row for row in result.get("items") or []
                    if row.get("totalDiscrepancyQuantity", 0) < 0]:
            await evaluate(ctx, page.WRITE.replace("__INPUT__", json.dumps({
                "shipmentId": claim["shipment_id"], "action": "reason",
                "merchantSku": row.get("merchantSKU"), "reasonCode": "UNKNOWN"})),
                readonly=False)
        text = str(claim.get("claim_text") or "").strip()
        if not text or len(text) > 1000 or "{{" in text:
            return blocked(store, claim, "索赔说明为空或不符合页面限制")
        await evaluate(ctx, page.WRITE.replace("__INPUT__", json.dumps({
            "shipmentId": claim["shipment_id"], "action": "text", "claimText": text})),
            readonly=False)
        preview = await evaluate(ctx, page.PREVIEW, readonly=True)
        if preview.get("disabled") or preview.get("hosts") != 1:
            repository.mark(store, claim["id"], "BLOCKED", "提交按钮不可用，未提交")
            return NeedsReview("提交按钮不可用，未提交")
        ctx.mark_submitted()
        await evaluate(ctx, page.CLICK_SUBMIT, readonly=False)
        readback = await evaluate(ctx, page.INQUIRY.replace(
            "__SHIPMENT__", json.dumps(claim["shipment_id"])), readonly=True)
    except WindowNotReady:
        raise
    except Exception as exc:
        text = str(exc)
        if any(token in text for token in WINDOW_TOKENS):
            raise WindowNotReady(text) from exc
        if ctx.submitted:
            raise
        if any(token in text for token in CONFLICT_TOKENS):
            repository.mark(store, claim["id"], "BLOCKED", text)
            return NeedsReview(f"页面需要人工确认：{text}")
        if any(token in text for token in DATA_TOKENS):
            return blocked(store, claim, text)
        raise
    submitted_case = str(readback.get("caseId") or "")
    if not submitted_case:
        repository.mark(store, claim["id"], "SUBMISSION_UNKNOWN", "提交后没有读到 Case 编号")
        return NeedsReview("提交后没有读到 Case 编号")
    repository.mark(store, claim["id"], "SUBMITTED", "已提交", status="SUBMITTED_PENDING",
                    case_id=submitted_case,
                    inquiry_status=str(readback.get("inquiryStatus") or ""))
    ctx.log("claim_submitted", {"claim": claim["source_claim_id"],
                                "shipment": claim["shipment_id"],
                                "caseId": submitted_case,
                                "attachments": len(files)})
    return Succeeded(f"Case ID {submitted_case}")
