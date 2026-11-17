"""索赔提交：在卖家中心写草稿、预览确认、点击提交并回读 Case。

只在核验通过（step=VERIFIED）后执行；写入前重新读一次页面，
身份/资格/短缺行有任何变化就退回 BLOCKED，不整批作废。
"""
import base64
import hashlib
import json
from pathlib import Path

from . import page, repository
from .check import evaluate, page_origin, verify
from ...tools import sellercentral as market

CHUNK = 6000


def _mark(manager, claim, step, reason, execution_id=None, **changes):
    repository.mark(manager, claim["id"], step, reason, execution_id, **changes)


def _files(manager, claim):
    files = []
    for row in repository.attachments(manager, claim["id"]):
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


async def _stage(ctx, shop, files):
    for item in files:
        key = item["sha256"]
        await evaluate(ctx, shop, page.STAGE_FILE.replace("__KEY__", json.dumps(key))
                       .replace("__CHUNK__", json.dumps("")))
        encoded = base64.b64encode(item["content"]).decode()
        for start in range(0, len(encoded), CHUNK):
            await evaluate(ctx, shop, page.STAGE_FILE
                           .replace("__KEY__", json.dumps(key))
                           .replace("__CHUNK__", json.dumps(encoded[start:start + CHUNK])))


def register(manager):
    async def submit(ctx):
        limit = int(ctx.input.get("limit", 1))
        target = ctx.input.get("claim_id")
        if target is not None:
            row = repository.by_id(manager, int(target))
            rows = [row] if row and row["step"] == "VERIFIED" else []
        else:
            rows = repository.by_step(manager, "VERIFIED", limit)
        if not rows:
            ctx.log("claim_submitted", {"checked": 0, "reason": "没有核验通过的索赔"})
            return {"checked": 0, "submitted": 0, "unknown": 0, "blocked": 0}
        login_wait = manager.timing_settings.read()["login_wait_seconds"]
        submitted = unknown = blocked = 0

        def mark(claim, step, reason, **changes):
            _mark(manager, claim, step, reason, ctx.id, **changes)

        # 同一店铺的索赔放在一起处理：一个店铺只借一次窗口，整店铺处理完再归还。
        rows = sorted(rows, key=lambda row: (str(row["sid"]), row["id"]))
        lease, lease_sid = None, None
        try:
            for claim in rows:
                site = "UK" if claim["site"] == "GB" else claim["site"]
                marketplace_id = market.CODE_IDS.get(site)
                if not marketplace_id:
                    mark(claim, "BLOCKED", f"站点 {claim['site'] or '空'} 没有对应的地址")
                    blocked += 1
                    continue
                try:
                    if str(claim["sid"]) != lease_sid:
                        if lease is not None:
                            try:
                                await ctx.release(lease["id"])
                            except Exception:
                                pass
                        lease, lease_sid = None, None
                        lease = await ctx.step_window(claim["sid"])
                        lease_sid = str(claim["sid"])
                    shop = lease["shop_id"]
                except Exception as exc:
                    lease, lease_sid = None, None
                    mark(claim, "BLOCKED", f"申请店铺窗口失败：{exc}")
                    blocked += 1
                    continue
                try:
                    state, _code = await market.prepare(ctx, shop, marketplace_id, login_wait)
                    if state.get("gate") != "LOGGED_IN":
                        mark(claim, "BLOCKED", f"店铺没有完成登录（{state.get('gate')}）")
                        blocked += 1
                        continue
                    result = await evaluate(ctx, shop, page.READ.replace(
                        "__INPUT__", json.dumps({"origin": page_origin(state, claim["site"]),
                                                 "shipmentId": claim["shipment_id"]})))
                    problem = verify(claim, result)
                    inquiry = (result.get("eligibility") or {}).get("inquiry") or {}
                    case_id = str(inquiry.get("caseId") or "")
                    if case_id and problem == f"该货件已有 Case {case_id}":
                        # 人工已经开过案：不再重复提交，直接沿用并交给回填收口。
                        mark(claim, "SUBMITTED", f"沿用亚马逊已有 Case {case_id}",
                             status="SUBMITTED_PENDING", case_id=case_id,
                             inquiry_status=str(inquiry.get("inquiryStatus") or ""))
                        ctx.log("claim_adopted", {"claim": claim["source_claim_id"],
                                                   "shipment": claim["shipment_id"],
                                                   "caseId": case_id})
                        submitted += 1
                        continue
                    if problem:
                        mark(claim, "BLOCKED", problem, evidence=json.dumps(result)[:20000])
                        blocked += 1
                        continue
                    files = _files(manager, claim)
                    await _stage(ctx, shop, files)
                    for item in files:
                        await evaluate(ctx, shop, page.WRITE.replace("__INPUT__", json.dumps({
                            "shipmentId": claim["shipment_id"], "action": "upload",
                            "file": {key: item[key] for key in
                                     ("name", "proofType", "mediaType", "bytes", "sha256")}})))
                    for row in [row for row in result.get("items") or []
                                if row.get("totalDiscrepancyQuantity", 0) < 0]:
                        await evaluate(ctx, shop, page.WRITE.replace("__INPUT__", json.dumps({
                            "shipmentId": claim["shipment_id"], "action": "reason",
                            "merchantSku": row.get("merchantSKU"), "reasonCode": "UNKNOWN"})))
                    text = str(claim.get("claim_text") or "").strip()
                    if not text or len(text) > 1000 or "{{" in text:
                        raise RuntimeError("索赔说明为空或不符合页面限制")
                    await evaluate(ctx, shop, page.WRITE.replace("__INPUT__", json.dumps({
                        "shipmentId": claim["shipment_id"], "action": "text", "claimText": text})))
                    preview = await evaluate(ctx, shop, page.PREVIEW)
                    if preview.get("disabled") or preview.get("hosts") != 1:
                        raise RuntimeError("提交按钮不可用，未提交")
                    await evaluate(ctx, shop, page.CLICK_SUBMIT)
                    readback = await evaluate(ctx, shop, page.INQUIRY.replace(
                        "__SHIPMENT__", json.dumps(claim["shipment_id"])))
                    submitted_case = str(readback.get("caseId") or "")
                    if submitted_case:
                        mark(claim, "SUBMITTED", "已提交", status="SUBMITTED_PENDING",
                             case_id=submitted_case,
                             inquiry_status=str(readback.get("inquiryStatus") or ""))
                        ctx.log("claim_submitted", {"claim": claim["source_claim_id"],
                                                     "shipment": claim["shipment_id"],
                                                     "caseId": submitted_case,
                                                     "attachments": len(files)})
                        submitted += 1
                    else:
                        mark(claim, "SUBMISSION_UNKNOWN", "提交后没有读到 Case 编号")
                        unknown += 1
                except Exception as exc:
                    mark(claim, "BLOCKED", f"提交失败：{exc}")
                    blocked += 1
        finally:
            if lease is not None:
                try:
                    await ctx.release(lease["id"])
                except Exception:
                    pass
        return {"checked": len(rows), "submitted": submitted, "unknown": unknown,
                "blocked": blocked}

    manager.register("claims.submit", submit)
