"""索赔台账：本员工业务表的唯一读写入口，handler 不直接写 SQL。

业务状态只存 PRD 的七个；处理阶段（待核验/受阻等）单独一列，只服务取数与重试。
每次处理留一行批次，批次状态取执行状态，不在业务表里另存一套。
"""
import json
import time

from . import rules


def by_source(manager, source_id):
    return manager.store.one(
        "SELECT * FROM claim_case WHERE source_claim_id=?", (str(source_id),))


def by_id(manager, claim_id):
    return manager.store.one("SELECT * FROM claim_case WHERE id=?", (int(claim_id),))


def upsert_source(manager, values, now):
    """登记或更新来源快照；返回 added / updated / unchanged。"""
    existing = by_source(manager, values["source_claim_id"])
    if existing is None:
        manager.store.insert("claim_case", {
            **values, "status": "NOT_SUBMITTED", "step": "INBOX", "reason": "", "case_id": "",
            "inquiry_status": "", "claim_text": "", "operator_name": "", "erp_status": "",
            "erp_written_at": None, "evidence": "", "created_at": now, "updated_at": now})
        return "added"
    changed = {key: value for key, value in values.items() if existing.get(key) != value}
    if not changed:
        return "unchanged"
    manager.store.update("claim_case", existing["id"], **changed, updated_at=now)
    return "updated"


def by_step(manager, step, limit):
    return manager.store.all(
        "SELECT * FROM claim_case WHERE step=? ORDER BY id LIMIT ?", (step, int(limit)))


def retry_candidates(manager, before, text_before, limit, retryable, text_blocked):
    """受阻记录里可以自动重试的一批：文案问题走慢重试，其余按普通间隔。"""
    rows = manager.store.all(
        "SELECT * FROM claim_case WHERE step='BLOCKED' AND updated_at<=? "
        "ORDER BY updated_at LIMIT ?", (float(max(before, text_before)), int(limit) * 4))
    return [row for row in rows
            if retryable(row["reason"])
            and row["updated_at"] <= (text_before if text_blocked(row["reason"]) else before)][:int(limit)]


def requeue(manager, claim_id):
    """把一条受阻索赔放回待核验；业务状态不动，历史批次保留。"""
    manager.store.update("claim_case", int(claim_id), step="INBOX", reason="",
                         updated_at=time.time())


def mark(manager, claim_id, step, reason, execution_id=None, status=None, **changes):
    """写处理阶段与原因，并按差评台账的同一形状留下这次处理批次。

    业务状态只在改变时显式传入，避免"受阻"这类流程事件覆盖赔付结果。
    """
    if step not in rules.STEPS:
        raise ValueError(f"未知处理阶段：{step}")
    if status is not None and status not in rules.STATUSES:
        raise ValueError(f"未知索赔状态：{status}")
    now = time.time()
    fields = {"step": step, "reason": reason, "updated_at": now, **changes}
    if status is not None:
        fields["status"] = status
    manager.store.update("claim_case", claim_id, **fields)
    manager.store.insert("claim_case_run", {
        "claim_id": claim_id, "execution_id": execution_id,
        "step": step, "reason": reason, "at": now})


def case_runs(manager, claim_ids):
    result = {}
    if not claim_ids:
        return result
    marks = ",".join("?" * len(claim_ids))
    for run in manager.store.all(
            f"SELECT r.id,r.claim_id,r.execution_id,r.step,r.reason,r.at,"
            f"e.status AS run_status FROM claim_case_run r "
            f"LEFT JOIN execution_info e ON e.id=r.execution_id "
            f"WHERE r.claim_id IN ({marks}) ORDER BY r.at DESC", claim_ids):
        result.setdefault(run["claim_id"], []).append({
            "id": run["id"], "execution_id": run["execution_id"],
            "status": run["run_status"] or "", "step": run["step"],
            "reason": run["reason"], "at": run["at"]})
    return result


def update(manager, claim_id, **changes):
    changes.setdefault("updated_at", time.time())
    manager.store.update("claim_case", claim_id, **changes)


def save_attachments(manager, claim_id, files):
    manager.store.execute("DELETE FROM claim_attachment WHERE claim_id=?", (claim_id,))
    now = time.time()
    for item in files:
        manager.store.insert("claim_attachment", {**item, "claim_id": claim_id, "created_at": now})


def attachments(manager, claim_id):
    return manager.store.all(
        "SELECT * FROM claim_attachment WHERE claim_id=? ORDER BY id", (claim_id,))


def add_event(manager, claim_id, kind, payload):
    manager.store.insert("claim_event", {
        "claim_id": claim_id, "kind": kind,
        "payload": json.dumps(payload, ensure_ascii=False)[:20000], "created_at": time.time()})


def writeback_targets(manager, limit=20):
    """已开案但 Case 编号还没写回 ERP 的记录。"""
    return manager.store.all(
        "SELECT * FROM claim_case WHERE status='SUBMITTED_PENDING' AND case_id<>'' "
        "AND erp_written_at IS NULL ORDER BY id LIMIT ?", (int(limit),))


def followup_targets(manager, limit=20):
    """Case 已写回、跟进状态还没回传成功的记录。"""
    return manager.store.all(
        "SELECT * FROM claim_case WHERE status='SUBMITTED_PENDING' AND case_id<>'' "
        "AND erp_written_at IS NOT NULL AND erp_status='' ORDER BY id LIMIT ?", (int(limit),))


def rejected_targets(manager, reasons, limit=20):
    """亚马逊判定的拒赔/无差异票：没有 Case，按契约回传「无需处理」。"""
    marks = ",".join("?" * len(reasons))
    return manager.store.all(
        f"SELECT * FROM claim_case WHERE status='NOT_SUBMITTED' AND step='BLOCKED' "
        f"AND reason IN ({marks}) AND case_id='' AND erp_status='' ORDER BY id LIMIT ?",
        (*reasons, int(limit)))


def detail_rows(manager, limit):
    return manager.store.all(
        "SELECT id,source_claim_id,shipment_id,store_name,site,status,step,case_id,reason,updated_at "
        "FROM claim_case ORDER BY id DESC LIMIT ?", (int(limit),))


def counts(manager):
    return manager.store.all("SELECT status,count(*) AS total FROM claim_case GROUP BY status")
