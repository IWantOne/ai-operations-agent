"""差评台账：本员工业务表的唯一读写入口，业务代码不直接写 SQL。"""
import json
import time


def by_order(store, sid, marketplace_id, order_id):
    return store.one(
        "SELECT id FROM feedback_case WHERE sid=? AND marketplace_id=? AND order_id=?",
        (sid, marketplace_id, order_id))


def by_id(store, case_id):
    return store.one("SELECT * FROM feedback_case WHERE id=?", (int(case_id),))


def touch(store, case_id, external_id, now):
    store.update("feedback_case", case_id, updated_at=now, external_id=external_id)


def insert_case(store, record, now):
    return store.insert("feedback_case", {
        **record, "status": "NEW", "step": "APPLY",
        "reason": "", "created_at": now, "updated_at": now})


def set_step(store, case_id, step):
    store.update("feedback_case", int(case_id), step=step, updated_at=time.time())


def update_case(store, case_id, **changes):
    changes.setdefault("updated_at", time.time())
    store.update("feedback_case", case_id, **changes)


def mark(store, case_id, status, reason, evidence):
    """记录业务结果与批次；status/step 只是业务事实，不参与框架排队。"""
    now = time.time()
    case = store.one("SELECT execution_id FROM feedback_case WHERE id=?", (case_id,))
    step = "REPORT" if status in {"SUBMITTED", "REMOVED"} else "DONE"
    store.update("feedback_case", case_id, status=status, step=step,
                 reason=reason,
                 evidence=json.dumps(evidence, ensure_ascii=False), updated_at=now)
    store.insert("feedback_case_run", {
        "case_id": case_id, "execution_id": case["execution_id"] if case else None,
        "status": status, "reason": reason, "at": now})
