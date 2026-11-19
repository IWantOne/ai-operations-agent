"""FBA 成本台账：候选、历史下限、批次与尝试的唯一读写入口。"""
import hashlib
import time


def business_key(merchant, marketplace, fnsku):
    return hashlib.sha256("|".join((str(merchant), str(marketplace), str(fnsku))).encode()).hexdigest()


def amazon_accounts(store):
    """启用的亚马逊紫鸟账号：每个账号一个代表 sid（该账号下最小正数 sid）。"""
    return store.all(
        "SELECT b.browser_id AS account, MIN(CAST(b.sid AS INTEGER)) AS sid "
        "FROM store_binding b JOIN store_info i ON i.shop_id=b.browser_id "
        "WHERE i.expired=0 AND i.platform LIKE '亚马逊%' AND CAST(b.sid AS INTEGER)>0 "
        "GROUP BY b.browser_id ORDER BY b.browser_id")


def upsert_candidate(store, values):
    """按业务键登记或更新候选；返回是否新增。"""
    existing = store.one(
        "SELECT id FROM fba_cost_candidate WHERE business_key=?", (values["business_key"],))
    now = time.time()
    if existing:
        store.update("fba_cost_candidate", existing["id"], **values, updated_at=now)
        return False
    store.insert("fba_cost_candidate", {**values, "created_at": now, "updated_at": now})
    return True


def by_keys(store, keys):
    """按业务键取候选；分块查询，避免超出 SQLite 参数上限。"""
    keys = list(keys)
    rows = []
    for start in range(0, len(keys), 900):
        chunk = keys[start:start + 900]
        marks = ",".join("?" for _ in chunk)
        rows.extend(store.all(
            f"SELECT * FROM fba_cost_candidate WHERE business_key IN ({marks})", tuple(chunk)))
    return rows


def detail_rows(store, limit):
    return store.all(
        "SELECT id,marketplace,merchant,fnsku,asin,currency,before_cost,candidate,state,reason,updated_at "
        "FROM fba_cost_candidate ORDER BY id DESC LIMIT ?", (int(limit),))


def counts(store):
    return store.all(
        "SELECT state,count(*) AS total FROM fba_cost_candidate GROUP BY state")


def prepared(store, limit):
    return store.all(
        "SELECT * FROM fba_cost_candidate WHERE state='PREPARED_NOT_SUBMITTED' ORDER BY id LIMIT ?",
        (int(limit),))


def mark_candidate(store, business_key, state, reason=""):
    row = store.one("SELECT id FROM fba_cost_candidate WHERE business_key=?", (business_key,))
    if row is None:
        return False
    store.update("fba_cost_candidate", row["id"], state=state, reason=reason,
                 updated_at=time.time())
    return True


def add_observation(store, values):
    """记录一条历史成本下限；同一（业务键、类型、金额）只登记一次。"""
    digest = hashlib.sha256(
        "|".join((str(values["kind"]), str(values["business_key"]), str(values["amount"]))).encode()
    ).hexdigest()
    if store.one("SELECT id FROM fba_cost_observation WHERE digest=?", (digest,)):
        return False
    store.insert("fba_cost_observation", {**values, "digest": digest,
                                          "created_at": time.time()})
    return True


def floors(store, business_key):
    """该业务键已观察到的全部成本下限（AMAZON、批准、官方模板金额）。"""
    return store.all(
        "SELECT kind,amount,observed_at,evidence FROM fba_cost_observation "
        "WHERE business_key=? ORDER BY id", (business_key,))


def attempt_exists(store, merchant, marketplace, fnsku):
    return store.one(
        "SELECT id FROM fba_cost_attempt WHERE merchant=? AND marketplace=? AND fnsku=?",
        (merchant, marketplace, fnsku)) is not None


def create_batch(store, values):
    now = time.time()
    return store.insert("fba_cost_batch", {**values, "created_at": now, "updated_at": now})


def update_batch(store, batch_id, **changes):
    row = store.one("SELECT id FROM fba_cost_batch WHERE batch_id=?", (batch_id,))
    if row is None:
        raise ValueError(f"批次不存在：{batch_id}")
    store.update("fba_cost_batch", row["id"], **changes, updated_at=time.time())


def create_attempt(store, values):
    now = time.time()
    return store.insert("fba_cost_attempt", {**values, "created_at": now, "updated_at": now})


def update_attempt(store, attempt_id, **changes):
    store.update("fba_cost_attempt", attempt_id, **changes, updated_at=time.time())


def readback_attempts(store, sid, limit):
    """本店铺只读回查的尝试：尚未确认成功；需证明文件的不再重查。"""
    return store.all(
        "SELECT * FROM fba_cost_attempt WHERE state NOT IN ('VERIFIED','DOCUMENT_REQUIRED') "
        "AND sid=? ORDER BY id LIMIT ?", (str(sid), int(limit)))


def attempt(store, attempt_id):
    return store.one("SELECT * FROM fba_cost_attempt WHERE id=?", (int(attempt_id),))


def batch_pending(store, batch_id):
    row = store.one(
        "SELECT count(*) AS total FROM fba_cost_attempt WHERE batch_id=? "
        "AND state NOT IN ('VERIFIED','DOCUMENT_REQUIRED')", (batch_id,))
    return row["total"] if row else 0


def batch_counts(store, batch_id):
    return {row["state"]: row["total"] for row in store.all(
        "SELECT state,count(*) AS total FROM fba_cost_attempt WHERE batch_id=? GROUP BY state",
        (batch_id,))}
