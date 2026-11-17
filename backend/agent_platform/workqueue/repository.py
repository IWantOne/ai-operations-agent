"""业务条目队列的唯一 SQL 入口。"""
import json
import time

STATES = {"PENDING", "QUEUED", "RUNNING", "WAITING", "BLOCKED", "DONE", "FAILED"}
ACTIVE = {"PENDING", "WAITING"}


def enqueue(manager, employee_key, business_key, payload, step=""):
    """登记一条业务条目；已完成的条目不被新拉取覆盖。"""
    now = manager.clock()
    existing = manager.store.one(
        "SELECT * FROM work_item WHERE employee_key=? AND business_key=?",
        (str(employee_key), str(business_key)))
    if existing is None:
        return manager.store.insert("work_item", {
            "employee_key": str(employee_key), "business_key": str(business_key),
            "payload": json.dumps(payload, ensure_ascii=False), "state": "PENDING",
            "step": str(step or ""), "attempts": 0, "next_at": None,
            "reason": "", "evidence": "", "created_at": now, "updated_at": now,
        })
    if existing["state"] in ACTIVE:
        manager.store.update("work_item", existing["id"], payload=json.dumps(payload, ensure_ascii=False),
                             step=str(step or existing["step"]), updated_at=now)
    return existing["id"]


def find(manager, employee_key, business_key):
    return manager.store.one(
        "SELECT * FROM work_item WHERE employee_key=? AND business_key=?",
        (str(employee_key), str(business_key)))


def discard(manager, employee_key, business_key):
    """ERP 重置为新单时，旧条目连同状态一起删除，不能留给新单复用。"""
    manager.store.execute(
        "DELETE FROM work_item WHERE employee_key=? AND business_key=?",
        (str(employee_key), str(business_key)))


def claim(manager, employee_key=None, limit=1):
    """原子领取到期待处理条目；只改状态和 claimed_at，不扣业务次数。"""
    now = manager.clock()
    with manager.store.transaction():
        if employee_key:
            rows = manager.store.all(
                f"SELECT * FROM work_item WHERE employee_key=? AND state IN ('PENDING','WAITING') "
                f"AND (next_at IS NULL OR next_at<=?) ORDER BY id LIMIT ?",
                (str(employee_key), now, int(limit)))
        else:
            rows = manager.store.all(
                f"SELECT * FROM work_item WHERE state IN ('PENDING','WAITING') "
                f"AND (next_at IS NULL OR next_at<=?) ORDER BY id LIMIT ?",
                (now, int(limit)))
        for row in rows:
            manager.store.update("work_item", row["id"], state="QUEUED", claimed_at=now,
                                 updated_at=now)
            row["state"] = "QUEUED"
        return rows


def attach(manager, item_id, request_id):
    manager.store.update("work_item", int(item_id), execution_request_id=int(request_id),
                         updated_at=manager.clock())


def set_execution(manager, item_id, execution_id):
    manager.store.update("work_item", int(item_id), execution_id=int(execution_id),
                         updated_at=manager.clock())


def settle_category(manager, item_id, category, *, reason="", evidence="", step=None):
    """按失败类别结算：基础设施/业务可重试/结果未知/不可恢复。"""
    item = get(manager, item_id)
    if item is None:
        raise KeyError(item_id)
    now = manager.clock()
    attempts = int(item["attempts"] or 0)
    if category == "infra":
        state, delay = "WAITING", _base_delay(manager)
    elif category == "business":
        attempts += 1
        if attempts >= 3:
            state, delay = "BLOCKED", None
        else:
            state, delay = "WAITING", min(
                _base_delay(manager) * (2 ** (attempts - 1)), _cap_delay(manager))
    elif category == "unknown":
        state, delay = "BLOCKED", None
    elif category == "fatal":
        state, delay = "FAILED", None
    else:
        raise ValueError(f"未知失败类别：{category}")
    manager.store.update("work_item", int(item_id), state=state, attempts=attempts,
                         next_at=(now + delay) if delay is not None else None,
                         step=str(step or item["step"] or ""), reason=str(reason or ""),
                         evidence=str(evidence or ""), updated_at=now)
    return state


def _base_delay(manager):
    settings = getattr(manager, "timing_settings", None)
    if settings is None:
        return 1.0
    return float(settings.read()["retry_delay_seconds"])


def _cap_delay(manager):
    settings = getattr(manager, "timing_settings", None)
    if settings is None:
        return 60.0
    return float(settings.read()["retry_max_delay_seconds"])


def settle(manager, item_id, state, *, step=None, attempts=None, next_at=None,
           reason="", evidence=""):
    """执行结束回写条目；terminal 状态不再被 claim。"""
    if state not in STATES:
        raise ValueError(f"未知条目状态：{state}")
    changes = {"state": state, "reason": str(reason or ""),
               "evidence": str(evidence or ""), "updated_at": manager.clock()}
    if step is not None:
        changes["step"] = str(step)
    if attempts is not None:
        changes["attempts"] = int(attempts)
    if next_at is not None:
        changes["next_at"] = next_at
    manager.store.update("work_item", int(item_id), **changes)


def get(manager, item_id):
    return manager.store.one("SELECT * FROM work_item WHERE id=?", (int(item_id),))


def counts(manager):
    return manager.store.all(
        "SELECT employee_key,state,count(*) AS total FROM work_item GROUP BY employee_key,state")
