"""FBA 成本台账：候选、历史下限、批次与尝试的唯一读写入口。"""
import hashlib
import time


def business_key(merchant, marketplace, fnsku):
    return hashlib.sha256("|".join((str(merchant), str(marketplace), str(fnsku))).encode()).hexdigest()


def upsert_candidate(manager, values):
    """按业务键登记或更新候选；返回是否新增。"""
    existing = manager.store.one(
        "SELECT id FROM fba_cost_candidate WHERE business_key=?", (values["business_key"],))
    now = time.time()
    if existing:
        manager.store.update("fba_cost_candidate", existing["id"], **values, updated_at=now)
        return False
    manager.store.insert("fba_cost_candidate", {**values, "created_at": now, "updated_at": now})
    return True


def detail_rows(manager, limit):
    return manager.store.all(
        "SELECT id,marketplace,merchant,fnsku,asin,currency,before_cost,candidate,state,reason,updated_at "
        "FROM fba_cost_candidate ORDER BY id DESC LIMIT ?", (int(limit),))


def counts(manager):
    return manager.store.all(
        "SELECT state,count(*) AS total FROM fba_cost_candidate GROUP BY state")


def prepared(manager, limit):
    return manager.store.all(
        "SELECT * FROM fba_cost_candidate WHERE state='PREPARED_NOT_SUBMITTED' ORDER BY id LIMIT ?",
        (int(limit),))


def mark_candidate(manager, business_key, state, reason=""):
    row = manager.store.one("SELECT id FROM fba_cost_candidate WHERE business_key=?", (business_key,))
    if row is None:
        return False
    manager.store.update("fba_cost_candidate", row["id"], state=state, reason=reason,
                         updated_at=time.time())
    return True


def add_observation(manager, values):
    """记录一条历史成本下限；同一（业务键、类型、金额）只登记一次。"""
    digest = hashlib.sha256(
        "|".join((str(values["kind"]), str(values["business_key"]), str(values["amount"]))).encode()
    ).hexdigest()
    if manager.store.one("SELECT id FROM fba_cost_observation WHERE digest=?", (digest,)):
        return False
    manager.store.insert("fba_cost_observation", {**values, "digest": digest,
                                                  "created_at": time.time()})
    return True


def floors(manager, business_key):
    """该业务键已观察到的全部成本下限（AMAZON、批准、官方模板金额）。"""
    return manager.store.all(
        "SELECT kind,amount,observed_at,evidence FROM fba_cost_observation "
        "WHERE business_key=? ORDER BY id", (business_key,))


def attempt_exists(manager, merchant, marketplace, fnsku):
    return manager.store.one(
        "SELECT id FROM fba_cost_attempt WHERE merchant=? AND marketplace=? AND fnsku=?",
        (merchant, marketplace, fnsku)) is not None


def create_batch(manager, values):
    now = time.time()
    return manager.store.insert("fba_cost_batch", {**values, "created_at": now, "updated_at": now})


def update_batch(manager, batch_id, **changes):
    row = manager.store.one("SELECT id FROM fba_cost_batch WHERE batch_id=?", (batch_id,))
    if row is None:
        raise ValueError(f"批次不存在：{batch_id}")
    manager.store.update("fba_cost_batch", row["id"], **changes, updated_at=time.time())


def create_attempt(manager, values):
    now = time.time()
    return manager.store.insert("fba_cost_attempt", {**values, "created_at": now, "updated_at": now})


def update_attempt(manager, attempt_id, **changes):
    manager.store.update("fba_cost_attempt", attempt_id, **changes, updated_at=time.time())


def readback_attempts(manager, limit):
    """只读回查的尝试：有店铺 sid 且尚未确认成功；需证明文件的不再重查。"""
    return manager.store.all(
        "SELECT * FROM fba_cost_attempt WHERE state NOT IN ('VERIFIED','DOCUMENT_REQUIRED') "
        "AND sid!='' ORDER BY id LIMIT ?", (int(limit),))


def attempt(manager, attempt_id):
    return manager.store.one("SELECT * FROM fba_cost_attempt WHERE id=?", (int(attempt_id),))


def batch_pending(manager, batch_id):
    row = manager.store.one(
        "SELECT count(*) AS total FROM fba_cost_attempt WHERE batch_id=? "
        "AND state NOT IN ('VERIFIED','DOCUMENT_REQUIRED')", (batch_id,))
    return row["total"] if row else 0


def batch_counts(manager, batch_id):
    return {row["state"]: row["total"] for row in manager.store.all(
        "SELECT state,count(*) AS total FROM fba_cost_attempt WHERE batch_id=? GROUP BY state",
        (batch_id,))}
