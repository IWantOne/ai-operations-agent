"""FBA 成本提交：复核、模板下限、导出官方模板、按批次上传一次、跨来源回读。

提交闸门只认 manifest 顶层的 allow_submit；为 false 时只生成 Excel 并交人提交。
上传前 mark_submitted；上传失败或回读不一致不再重复上传，只回查。
"""
import asyncio
import base64
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from . import browser, page, repository, rules, workbook
from .audit import item_of
from .browser import evaluate

ROOT = Path(__file__).resolve().parents[4]
EVIDENCE = ROOT / "data" / "fba"
CHUNK = 12000
LANGUAGE = "zh_CN"


def allow_submit():
    """提交闸门只认 manifest 顶层 allow_submit；缺字段或类型不对直接报错。"""
    manifest = json.loads(Path(__file__).with_name("manifest.json").read_text(encoding="utf-8"))
    value = manifest.get("allow_submit")
    if type(value) is not bool:
        raise ValueError("manifest.allow_submit 必须是显式布尔值")
    return value


async def _download(ctx, erp, url, target, timeout):
    result = await ctx.call(asyncio.to_thread, erp.download, url, timeout, readonly=True)
    content = result["body"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return len(content)


def _groups(rows):
    """同一批次只包含同商户、同站点、同币种；按出现顺序返回全部批次。"""
    groups = {}
    for row in rows:
        key = (row["merchant"], row["marketplace"], row["currency"])
        groups.setdefault(key, []).append(row)
    return list(groups.values())


async def _stage(ctx, content):
    """把文件按块放进页面内存，返回上传所需的键与长度。"""
    key = uuid4().hex
    encoded = base64.b64encode(content).decode()
    await evaluate(ctx,
                   f"window.__fbaUpload=window.__fbaUpload||{{}};"
                   f"window.__fbaUpload[{json.dumps(key)}]={{parts:[],length:0}};"
                   "JSON.stringify({ready:true})")
    offset = 0
    for start in range(0, len(encoded), CHUNK):
        piece = encoded[start:start + CHUNK]
        await evaluate(ctx, page.STAGE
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


def _exclude(ctx, store, candidate, state, reason, marketplace):
    repository.mark_candidate(store, candidate["business_key"], state, reason)
    ctx.log("fba_candidate_excluded", {
        "marketplace": marketplace, "fnsku": candidate["fnsku"],
        "state": state, "reason": reason})


def _save_batch(ctx, entry):
    batches = list(ctx.progress.get("batches", []))
    batches.append(entry)
    ctx.save_progress({**ctx.progress, "batches": batches})


def _completed(ctx, allow_submit):
    """已完成的批次：提交过的；或只生成 Excel 且当前仍未授权提交的。"""
    done = {}
    for entry in ctx.progress.get("batches", []):
        if entry.get("submitted") or not allow_submit:
            done[entry["batch_key"]] = entry
    return done


async def submit(ctx, erp, keys, *, allow_submit, max_pages=40):
    """按候选业务键逐批提交；返回本店铺的提交、回读与 Excel 结果。"""
    store = ctx.services.store
    timing = ctx.services.timing.read()
    rows = repository.by_keys(store, keys)
    stats = {"prepared": len(rows), "submitted": 0, "verified": 0, "document": 0,
             "unknown": 0, "excluded": 0, "excel": []}
    if not rows:
        return stats
    done = _completed(ctx, allow_submit)
    for entry in done.values():
        if entry.get("excel"):
            stats["excel"].append(entry["excel"])
    for group in _groups(rows):
        merchant, marketplace, currency = (group[0]["merchant"], group[0]["marketplace"],
                                           group[0]["currency"])
        batch_key = f"{merchant}|{marketplace}|{currency}"
        if batch_key in done:
            continue
        todo = [row for row in group if not repository.attempt_exists(
            store, merchant, marketplace, row["fnsku"])]
        if not todo:
            continue
        candidates = {row["fnsku"]: row for row in todo}
        changes = []
        batch_id = None
        reserved = False
        reserved_candidates = []
        try:
            origin = await browser.goto_cost(ctx)
            await browser.select_market(ctx, marketplace)
            catalog = await evaluate(ctx, page.CATALOG)
            entry = next((item for item in catalog["marketplaces"]
                          if item["id"] == marketplace), None)
            if not entry or merchant not in entry["merchants"]:
                raise RuntimeError("当前账号的市场/商户与候选不一致")
            await evaluate(ctx, page.SCOPE.replace("__INPUT__", json.dumps({
                "marketplaceId": marketplace, "merchantId": merchant})))

            # 提交前重新读一次：资格、身份、金额都必须与候选一致；变化的行排除，不整批作废。
            observed_at = datetime.now(timezone.utc).isoformat()
            summary = await evaluate(ctx, page.SUMMARY.replace("__INPUT__", json.dumps({
                "marketplaceId": marketplace, "merchantId": merchant, "maxPages": max_pages})))
            by_fnsku = {row.get("fnsku"): row for row in summary.get("items") or []}
            fresh = timing["fba_current_cost_max_age_seconds"]
            dropped = []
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
                    floors=repository.floors(store, key))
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
                state = "NEEDS_PRECISION_DECISION" if "日元" in reason else "EXCLUDED_BY_SKILL"
                _exclude(ctx, store, candidate, state, reason, marketplace)
                stats["excluded"] += 1
            if not changes:
                ctx.log("fba_batch_failed", {"reason": "复核后没有可提交的候选"})
                continue

            report = await evaluate(ctx, page.REPORT.replace("__INPUT__", json.dumps({
                "marketplaceId": marketplace, "merchantId": merchant, "language": LANGUAGE})))
            if not report.get("readyToDownload") or not report.get("location"):
                raise RuntimeError("官方报告未就绪，未提交")

            batch_id = uuid4().hex
            folder = EVIDENCE / batch_id
            original = folder / "original.xlsx"
            prepared = folder / "prepared.xlsx"
            await _download(ctx, erp(), report["location"], original,
                            timing["fba_report_download_seconds"])
            changes, rejected, floors = _template_floors(original, changes)
            for fnsku, reason in rejected.items():
                row = candidates.get(fnsku)
                if row is not None:
                    _exclude(ctx, store, row, "EXCLUDED_BY_SKILL", reason, marketplace)
                    stats["excluded"] += 1
            if not changes:
                ctx.log("fba_batch_failed", {"reason": "模板下限校验后没有可提交的候选"})
                continue
            written = workbook.prepare(original, prepared, changes, marketplace=marketplace)
            for floor in floors:
                row = candidates.get(floor["fnsku"])
                if row is None:
                    continue
                repository.add_observation(store, {
                    "business_key": row["business_key"], "merchant": merchant,
                    "marketplace": marketplace, "fnsku": floor["fnsku"], "currency": currency,
                    "kind": floor["kind"], "amount": floor["amount"],
                    "evidence": str(original), "observed_at": observed_at})
            content = prepared.read_bytes()

            if not allow_submit:
                stats["excel"].append(str(prepared))
                _save_batch(ctx, {"batch_key": batch_key, "excel": str(prepared),
                                  "submitted": False})
                continue

            repository.create_batch(store, {
                "batch_id": batch_id, "merchant": merchant, "marketplace": marketplace,
                "currency": currency, "workbook_sha256": written["preparedSha256"],
                "original_sha256": written["originalSha256"], "status": "RESERVED",
                "reason": "", "workbook_path": str(prepared)})
            reserved = True
            attempts = []
            for change in changes:
                candidate = candidates[change["fnsku"]]
                reserved_candidates.append(candidate)
                attempt_id = repository.create_attempt(store, {
                    "batch_id": batch_id, "sid": ctx.item.sid, "merchant": merchant,
                    "marketplace": marketplace, "fnsku": change["fnsku"],
                    "asin": change["asin"], "msku": candidate["msku"],
                    "target": change["target"], "before_cost": candidate["before_cost"],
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

            repository.update_batch(store, batch_id, status="STARTED")
            for _change, attempt_id in attempts:
                repository.update_attempt(store, attempt_id, state="STARTED")
            ctx.log("fba_batch_started", {"batch": batch_id})
            staged = await _stage(ctx, content)
            ctx.mark_submitted()
            uploaded = await evaluate(ctx, page.UPLOAD.replace("__INPUT__", json.dumps({
                "key": staged["key"], "encoded": staged["encoded"], "bytes": staged["bytes"],
                "sha256": written["preparedSha256"], "marketplaceId": marketplace,
                "merchantId": merchant, "batchId": batch_id})))
            if uploaded.get("putStatus") != 200:
                raise RuntimeError(f"模板上传未成功：{uploaded}")
            repository.update_batch(store, batch_id, status="UPLOADED")
            for _change, attempt_id in attempts:
                repository.update_attempt(store, attempt_id, state="UPLOADED")
            ctx.log("fba_batch_uploaded", {"batch": batch_id, "bytes": uploaded.get("bytes")})

            await asyncio.sleep(timing["fba_readback_wait_seconds"])
            readback = await evaluate(ctx, page.READBACK.replace("__INPUT__", json.dumps({
                "marketplaceId": marketplace, "merchantId": merchant,
                "fnskus": [change["fnsku"] for change in changes], "maxPages": max_pages})))
            found = readback.get("found") or {}
            receipts = readback.get("receipts") or {}
            verified = unknown = document = 0
            for change, attempt_id in attempts:
                row = found.get(change["fnsku"])
                item = {"fnsku": change["fnsku"], "asin": change["asin"],
                        "msku": candidates[change["fnsku"]]["msku"],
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
                    repository.update_attempt(store, attempt_id, state="VERIFIED", readback=payload)
                    repository.mark_candidate(store, _business_key(merchant, marketplace,
                                                                   change["fnsku"]), "APPROVED", "")
                    repository.add_observation(store, {
                        "business_key": _business_key(merchant, marketplace, change["fnsku"]),
                        "merchant": merchant, "marketplace": marketplace,
                        "fnsku": change["fnsku"], "currency": currency,
                        "kind": "SELLER", "amount": change["target"],
                        "evidence": f"readback:{batch_id}", "observed_at": observed_at})
                    verified += 1
                elif verdict["state"] == "DOCUMENT_REQUIRED":
                    repository.update_attempt(store, attempt_id,
                                              state="DOCUMENT_REQUIRED", readback=payload)
                    repository.mark_candidate(store, _business_key(merchant, marketplace,
                                                                   change["fnsku"]),
                                              "SKIPPED_DOCUMENT_REQUIRED", "需证明文件")
                    document += 1
                else:
                    repository.update_attempt(store, attempt_id, state="UNKNOWN", readback=payload)
                    repository.mark_candidate(store, _business_key(merchant, marketplace,
                                                                   change["fnsku"]),
                                              "UNKNOWN", verdict.get("reason") or "回查未确认")
                    unknown += 1
            if unknown:
                state, reason = "UNKNOWN", "部分候选回查未确认"
            elif document:
                state, reason = "DOCUMENT_REQUIRED", "部分候选需证明文件"
            else:
                state, reason = "VERIFIED", ""
            repository.update_batch(store, batch_id, status=state, reason=reason)
            if state == "VERIFIED":
                ctx.log("fba_batch_verified", {"batch": batch_id, "rows": verified})
            else:
                ctx.log("fba_batch_failed", {"batch": batch_id, "verified": verified,
                                              "document": document, "unknown": unknown})
            stats["submitted"] += len(changes)
            stats["verified"] += verified
            stats["document"] += document
            stats["unknown"] += unknown
            _save_batch(ctx, {"batch_key": batch_key, "batch": batch_id,
                              "submitted": True, "state": state})
        except Exception as exc:
            # 预留之后的失败不能再回到「可提交」，否则同一业务键会被提交第二次。
            if reserved:
                repository.update_batch(store, batch_id, status="UNKNOWN", reason=str(exc)[:500])
                for candidate in reserved_candidates:
                    repository.mark_candidate(store, candidate["business_key"], "UNKNOWN",
                                              str(exc)[:500])
            else:
                for change in changes:
                    candidate = candidates.get(change["fnsku"])
                    if candidate is not None:
                        repository.mark_candidate(store, candidate["business_key"],
                                                  "PREPARED_NOT_SUBMITTED", str(exc)[:500])
            ctx.log("fba_batch_failed", {"reason": str(exc)[:300]})
            raise
    return stats


def _business_key(merchant, marketplace, fnsku):
    return rules.business_key(merchant, marketplace, fnsku)
