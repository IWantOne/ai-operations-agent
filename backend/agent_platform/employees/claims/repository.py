"""索赔台账：本员工业务表的唯一读写入口。

业务状态只存七态；处理阶段（待核验/受阻等）单独一列，只作为业务记录。
排队状态只看框架队列，本文件不参与排队或重跑。
"""
import json
import time

from . import rules


def by_source(store, source_id):
    return store.one(
        "SELECT * FROM claim_case WHERE source_claim_id=?", (str(source_id),))


def by_id(store, claim_id):
    return store.one("SELECT * FROM claim_case WHERE id=?", (int(claim_id),))


def upsert_source(store, values, now):
    """登记或更新来源快照；返回 added / updated / unchanged。"""
    existing = by_source(store, values["source_claim_id"])
    if existing is None:
        store.insert("claim_case", {
            **values, "status": "NOT_SUBMITTED", "step": "INBOX", "reason": "", "case_id": "",
            "inquiry_status": "", "claim_text": "", "operator_name": "", "erp_status": "",
            "erp_written_at": None, "evidence": "", "created_at": now, "updated_at": now})
        return "added"
    changed = {key: value for key, value in values.items() if existing.get(key) != value}
    if not changed:
        return "unchanged"
    store.update("claim_case", existing["id"], **changed, updated_at=now)
    return "updated"


def mark(store, claim_id, step, reason, status=None, **changes):
    """写处理阶段与原因，并留下这次处理批次。

    业务状态只在改变时显式传入，避免“受阻”这类流程事件覆盖赔付结果。
    """
    if step not in rules.STEPS:
        raise ValueError(f"未知处理阶段：{step}")
    if status is not None and status not in rules.STATUSES:
        raise ValueError(f"未知索赔状态：{status}")
    now = time.time()
    fields = {"step": step, "reason": reason, "updated_at": now, **changes}
    if status is not None:
        fields["status"] = status
    store.update("claim_case", claim_id, **fields)
    store.insert("claim_case_run", {
        "claim_id": claim_id, "execution_id": None,
        "step": step, "reason": reason, "at": now})


def update(store, claim_id, **changes):
    changes.setdefault("updated_at", time.time())
    store.update("claim_case", claim_id, **changes)


def save_attachments(store, claim_id, files):
    store.execute("DELETE FROM claim_attachment WHERE claim_id=?", (claim_id,))
    now = time.time()
    for item in files:
        store.insert("claim_attachment", {**item, "claim_id": claim_id, "created_at": now})


def attachments(store, claim_id):
    return store.all(
        "SELECT * FROM claim_attachment WHERE claim_id=? ORDER BY id", (claim_id,))


def add_event(store, claim_id, kind, payload):
    store.insert("claim_event", {
        "claim_id": claim_id, "kind": kind,
        "payload": json.dumps(payload, ensure_ascii=False)[:20000], "created_at": time.time()})


def writeback_targets(store, limit=20):
    """已开案但 Case 编号还没写回 ERP 的记录。"""
    return store.all(
        "SELECT * FROM claim_case WHERE status='SUBMITTED_PENDING' AND case_id<>'' "
        "AND erp_written_at IS NULL ORDER BY id LIMIT ?", (int(limit),))


def followup_targets(store, limit=20):
    """Case 已写回、跟进状态还没回传成功的记录。"""
    return store.all(
        "SELECT * FROM claim_case WHERE status='SUBMITTED_PENDING' AND case_id<>'' "
        "AND erp_written_at IS NOT NULL AND erp_status='' ORDER BY id LIMIT ?", (int(limit),))


def rejected_targets(store, reasons, limit=20):
    """亚马逊判定的拒赔/无差异票：没有 Case，可按契约回传「无需处理」。"""
    marks = ",".join("?" for _ in reasons)
    return store.all(
        f"SELECT * FROM claim_case WHERE status='NOT_SUBMITTED' AND step='BLOCKED' "
        f"AND reason IN ({marks}) AND case_id='' AND erp_status='' ORDER BY id LIMIT ?",
        (*reasons, int(limit)))


def detail_rows(store, limit):
    return store.all(
        "SELECT id,source_claim_id,shipment_id,store_name,site,status,step,case_id,reason,updated_at "
        "FROM claim_case ORDER BY id DESC LIMIT ?", (int(limit),))


def counts(store):
    return store.all("SELECT status,count(*) AS total FROM claim_case GROUP BY status")
