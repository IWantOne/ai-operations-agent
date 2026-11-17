"""FBA 成本提交：复核、模板下限、导出官方模板、上传一次、跨来源回读。

未授权（allow_submit 不为 true）直接拒绝，不改任何状态。
上传前先落批次与预留；上传失败或回读不一致只回查，不重复上传。
"""
import base64
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from . import browser, page, repository, rules, workbook
from .audit import item_of
from .browser import evaluate
from ...connectors import amazon

ROOT = Path(__file__).resolve().parents[4]
EVIDENCE = ROOT / "data" / "fba"
CHUNK = 12000


def _download(url, target, timeout):
    content = amazon.download(url, timeout)["body"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return len(content)


def _group(rows):
    """一次只处理一个批次：同商户、同站点、同币种。"""
    if not rows:
        return []
    first = rows[0]
    return [row for row in rows
            if (row["merchant"], row["marketplace"], row["currency"])
            == (first["merchant"], first["marketplace"], first["currency"])]


async def _stage(ctx, shop, content):
    """把文件按块放进页面内存，返回上传所需的键与长度。"""
    key = uuid4().hex
    encoded = base64.b64encode(content).decode()
    await evaluate(ctx, shop,
                   f"window.__fbaUpload=window.__fbaUpload||{{}};"
                   f"window.__fbaUpload[{json.dumps(key)}]={{parts:[],length:0}};"
                   "JSON.stringify({ready:true})")
    offset = 0
    for start in range(0, len(encoded), CHUNK):
        piece = encoded[start:start + CHUNK]
        await evaluate(ctx, shop, page.STAGE
                       .replace("__KEY__", json.dumps(key))
                       .replace("__OFFSET__", str(offset))
                       .replace("__CHUNK__", json.dumps(piece)))
        offset += len(piece)
    return {"key": key, "encoded": len(encoded), "bytes": len(content)}


def _template_floors(original, changes):
    """模板里的 Amazon 预估成本/最新批准成本也是下限；不高于它们的行不进入上传。"""
    rows = workbook.readback(original)
    keep, rejected, floors = [], {}, []
    for change in changes:
        row = rows.get(change["fnsku"]) or {}
        target = Decimal(str(change["target"]))
        floor_values = []
        for key, kind in (("estimate", "TEMPLATE_AMAZON"), ("approved", "TEMPLATE_APPROVED")):
            text = str(row.get(key) or "").strip()
            if text in ("", "-"):
                continue
            try:
                value = Decimal(text)
            except (InvalidOperation, ValueError):
                rejected[change["fnsku"]] = f"模板金额无法解析：{key}"
                break
            floor_values.append((kind, value))
            if target <= value:
                rejected[change["fnsku"]] = f"候选不高于模板金额：{kind}"
                break
        else:
            keep.append(change)
            floors.extend({"fnsku": change["fnsku"], "kind": kind, "amount": str(value)}
                          for kind, value in floor_values)
    return keep, rejected, floors


def register(manager):
    async def submit(ctx):
        if ctx.input.get("allow_submit") is not True:
            raise ValueError("未授权提交：需在任务输入里显式设置 allow_submit=true")
        sid = str(ctx.input.get("sid") or "").strip()
        if not sid:
            raise ValueError("需要指定店铺 sid")
        limit = int(ctx.input.get("limit", 1))
        max_pages = int(ctx.input.get("max_pages", 40))
        rows = _group(repository.prepared(manager, limit))
        if not rows:
            ctx.log("fba_batch_failed", {"reason": "没有可提交的候选"})
            return {"prepared": 0, "uploaded": 0}
        merchant, marketplace, currency = (rows[0]["merchant"], rows[0]["marketplace"],
                                           rows[0]["currency"])
        todo = [row for row in rows if not repository.attempt_exists(
            manager, merchant, marketplace, row["fnsku"])]
        if not todo:
            ctx.log("fba_batch_failed", {"reason": "候选都已有提交记录，只回查"})
            return {"prepared": 0, "uploaded": 0}

        lease = await ctx.step_window(sid)
        shop = lease["shop_id"]
        batch_id = None
        reserved = False
        try:
            origin = await browser.goto_cost(ctx, shop)
            await browser.select_market(ctx, shop, marketplace)
            catalog = await evaluate(ctx, shop, page.CATALOG)
            entry = next((item for item in catalog["marketplaces"]
                          if item["id"] == marketplace), None)
            if not entry or merchant not in entry["merchants"]:
                raise RuntimeError("当前账号的市场/商户与候选不一致")
            await evaluate(ctx, shop, page.SCOPE.replace("__INPUT__", json.dumps({
                "marketplaceId": marketplace, "merchantId": merchant})))

            # 提交前重新读一次：资格、身份、金额都必须与候选一致；变化的行排除，不整批作废。
            observed_at = datetime.now(timezone.utc).isoformat()
            summary = await evaluate(ctx, shop, page.SUMMARY.replace("__INPUT__", json.dumps({
                "marketplaceId": marketplace, "merchantId": merchant, "maxPages": max_pages})))
            by_fnsku = {row.get("fnsku"): row for row in summary.get("items") or []}
            timing = manager.timing_settings.read()
            fresh = timing["fba_current_cost_max_age_seconds"]
            changes, dropped = [], []
            for candidate in todo:
                row = by_fnsku.get(candidate["fnsku"])
                if row is None:
                    dropped.append((candidate, "已不在成本列表，停止提交"))
                    continue
                evidence = f"{origin}/inventory-reimbursement/api/v1/cost-management/inventoryCostSummary"
                item = item_of(marketplace, merchant, row, observed_at, evidence)
                key = rules.business_key(merchant, marketplace, candidate["fnsku"])
                proposal = rules.plan(item, max_source_age=timing["fba_cost_source_max_age_seconds"])
                decision = rules.checked_candidate(
                    item, proposal, fresh_cost_age=fresh,
                    floors=repository.floors(manager, key))
                if (decision.get("state") != "PREPARED_NOT_SUBMITTED"
                        or decision.get("candidate") != candidate["candidate"]
                        or str(row.get("rmsCost")) != candidate["before_cost"]):
                    dropped.append((candidate, f"复核不通过：{decision.get('reason') or decision.get('state')}"))
                    continue
                if not rules.currency_precision(marketplace, decision["candidate"]):
                    dropped.append((candidate, "日元站目标含非零小数，需人工决定精度"))
                    continue
                changes.append({"fnsku": candidate["fnsku"], "asin": candidate["asin"],
                                "currency": currency, "target": candidate["candidate"]})
            for candidate, reason in dropped:
                repository.mark_candidate(
                    manager, candidate["business_key"],
                    "NEEDS_PRECISION_DECISION" if "日元" in reason else "EXCLUDED_BY_SKILL", reason)
                ctx.log("fba_candidate_excluded", {
                    "marketplace": marketplace, "fnsku": candidate["fnsku"],
                    "state": "EXCLUDED", "reason": reason})
            if not changes:
                ctx.log("fba_batch_failed", {"reason": "复核后没有可提交的候选"})
                return {"prepared": 0, "uploaded": 0}

            language = ctx.input.get("language") or "zh_CN"
            report = await evaluate(ctx, shop, page.REPORT.replace("__INPUT__", json.dumps({
                "marketplaceId": marketplace, "merchantId": merchant, "language": language})))
            if not report.get("readyToDownload") or not report.get("location"):
                raise RuntimeError("官方报告未就绪，未提交")

            batch_id = uuid4().hex
            folder = EVIDENCE / batch_id
            original = folder / "original.xlsx"
            prepared = folder / "prepared.xlsx"
            _download(report["location"], original, timing["fba_report_download_seconds"])
            changes, rejected, floors = _template_floors(original, changes)
            for fnsku, reason in rejected.items():
                row = next((item for item in todo if item["fnsku"] == fnsku), None)
                if row is not None:
                    repository.mark_candidate(manager, row["business_key"], "EXCLUDED_BY_SKILL", reason)
                    ctx.log("fba_candidate_excluded", {
                        "marketplace": marketplace, "fnsku": fnsku, "state": "EXCLUDED",
                        "reason": reason})
            if not changes:
                ctx.log("fba_batch_failed", {"reason": "模板下限校验后没有可提交的候选"})
                return {"prepared": 0, "uploaded": 0}
            written = workbook.prepare(original, prepared, changes, marketplace=marketplace)
            for floor in floors:
                row = next((item for item in todo if item["fnsku"] == floor["fnsku"]), None)
                if row is None:
                    continue
                repository.add_observation(manager, {
                    "business_key": row["business_key"], "merchant": merchant,
                    "marketplace": marketplace, "fnsku": floor["fnsku"], "currency": currency,
                    "kind": floor["kind"], "amount": floor["amount"],
                    "evidence": str(original), "observed_at": observed_at})
            content = prepared.read_bytes()

            repository.create_batch(manager, {
                "batch_id": batch_id, "merchant": merchant, "marketplace": marketplace,
                "currency": currency, "workbook_sha256": written["preparedSha256"],
                "original_sha256": written["originalSha256"], "status": "RESERVED",
                "reason": "", "workbook_path": str(prepared)})
            reserved = True
            attempts = []
            reserved_candidates = []
            for change in changes:
                candidate = next((item for item in todo if item["fnsku"] == change["fnsku"]), None)
                if candidate is not None:
                    reserved_candidates.append(candidate)
                attempt_id = repository.create_attempt(manager, {
                    "batch_id": batch_id, "sid": sid, "merchant": merchant,
                    "marketplace": marketplace, "fnsku": change["fnsku"],
                    "asin": change["asin"],
                    "msku": next((candidate["msku"] for candidate in todo
                                  if candidate["fnsku"] == change["fnsku"]), ""),
                    "target": change["target"],
                    "before_cost": next((candidate["before_cost"] for candidate in todo
                                         if candidate["fnsku"] == change["fnsku"]), ""),
                    "currency": currency, "state": "RESERVED",
                    "evidence": json.dumps({"original": str(original), "prepared": str(prepared),
                                            "originalSha256": written["originalSha256"],
                                            "preparedSha256": written["preparedSha256"],
                                            "reportRequest": report.get("requestUrl")},
                                           ensure_ascii=False),
                    "readback": ""})
                attempts.append((change, attempt_id))
            ctx.log("fba_batch_reserved", {"batch": batch_id, "marketplace": marketplace,
                                            "rows": len(changes)})

            repository.update_batch(manager, batch_id, status="STARTED")
            for _change, attempt_id in attempts:
                repository.update_attempt(manager, attempt_id, state="STARTED")
            ctx.log("fba_batch_started", {"batch": batch_id})
            staged = await _stage(ctx, shop, content)
            uploaded = await evaluate(ctx, shop, page.UPLOAD.replace("__INPUT__", json.dumps({
                "key": staged["key"], "encoded": staged["encoded"], "bytes": staged["bytes"],
                "sha256": written["preparedSha256"], "marketplaceId": marketplace,
                "merchantId": merchant, "batchId": batch_id})))
            if uploaded.get("putStatus") != 200:
                raise RuntimeError(f"模板上传未成功：{uploaded}")
            repository.update_batch(manager, batch_id, status="UPLOADED")
            for _change, attempt_id in attempts:
                repository.update_attempt(manager, attempt_id, state="UPLOADED")
            ctx.log("fba_batch_uploaded", {"batch": batch_id, "bytes": uploaded.get("bytes")})

            await ctx.sleep(timing["fba_readback_wait_seconds"])
            readback = await evaluate(ctx, shop, page.READBACK.replace("__INPUT__", json.dumps({
                "marketplaceId": marketplace, "merchantId": merchant,
                "fnskus": [change["fnsku"] for change in changes], "maxPages": max_pages})))
            found = readback.get("found") or {}
            receipts = readback.get("receipts") or {}
            verified = unknown = document = 0
            for change, attempt_id in attempts:
                row = found.get(change["fnsku"])
                item = {"fnsku": change["fnsku"], "asin": change["asin"],
                        "msku": next((candidate["msku"] for candidate in todo
                                      if candidate["fnsku"] == change["fnsku"]), ""),
                        "currency": currency}
                verdict = rules.verdict(row, item, change["target"])
                receipt = receipts.get((row or {}).get("receiptKey") or "") if row else None
                receipt_summary = None if not receipt else {
                    "url": receipt.get("url"), "status": receipt.get("status"),
                    "observedAt": receipt.get("observedAt")}
                payload = json.dumps({**verdict, "receipt": receipt_summary,
                                      "observedAt": readback.get("observedAt"),
                                      "truncatedSources": readback.get("truncatedSources") or [],
                                      "scannedItems": readback.get("scannedItems")},
                                     ensure_ascii=False)
                if verdict["state"] == "SUBMISSION_ACCEPTED":
                    repository.update_attempt(manager, attempt_id, state="VERIFIED", readback=payload)
                    repository.mark_candidate(manager, _business_key(merchant, marketplace,
                                                                     change["fnsku"]), "APPROVED", "")
                    repository.add_observation(manager, {
                        "business_key": _business_key(merchant, marketplace, change["fnsku"]),
                        "merchant": merchant, "marketplace": marketplace,
                        "fnsku": change["fnsku"], "currency": currency,
                        "kind": "SELLER", "amount": change["target"],
                        "evidence": f"readback:{batch_id}", "observed_at": observed_at})
                    verified += 1
                elif verdict["state"] == "DOCUMENT_REQUIRED":
                    repository.update_attempt(manager, attempt_id,
                                              state="DOCUMENT_REQUIRED", readback=payload)
                    repository.mark_candidate(manager, _business_key(merchant, marketplace,
                                                                     change["fnsku"]),
                                              "SKIPPED_DOCUMENT_REQUIRED", "需证明文件")
                    document += 1
                else:
                    repository.update_attempt(manager, attempt_id, state="UNKNOWN", readback=payload)
                    repository.mark_candidate(manager, _business_key(merchant, marketplace,
                                                                     change["fnsku"]),
                                              "UNKNOWN", verdict.get("reason") or "回查未确认")
                    unknown += 1
            if unknown:
                state, reason = "UNKNOWN", "部分候选回查未确认"
            elif document:
                state, reason = "DOCUMENT_REQUIRED", "部分候选需证明文件"
            else:
                state, reason = "VERIFIED", ""
            repository.update_batch(manager, batch_id, status=state, reason=reason)
            if state == "VERIFIED":
                ctx.log("fba_batch_verified", {"batch": batch_id, "rows": verified})
            else:
                ctx.log("fba_batch_failed", {"batch": batch_id, "verified": verified,
                                              "document": document, "unknown": unknown})
            return {"prepared": len(changes), "uploaded": 1, "verified": verified,
                    "document": document, "unknown": unknown}
        except Exception as exc:
            # 预留之后的失败不能再回到「可提交」，否则同一业务键会被提交第二次。
            if reserved:
                repository.update_batch(manager, batch_id, status="UNKNOWN",
                                        reason=str(exc)[:500])
                for candidate in reserved_candidates:
                    repository.mark_candidate(manager, candidate["business_key"], "UNKNOWN",
                                              str(exc)[:500])
            else:
                for candidate in todo:
                    repository.mark_candidate(manager, candidate["business_key"],
                                              "PREPARED_NOT_SUBMITTED", str(exc)[:500])
            ctx.log("fba_batch_failed", {"reason": str(exc)[:300]})
            raise
        finally:
            try:
                await ctx.release(lease["id"])
            except Exception:
                pass

    manager.register("fba.submit", submit)


def _business_key(merchant, marketplace, fnsku):
    return rules.business_key(merchant, marketplace, fnsku)
