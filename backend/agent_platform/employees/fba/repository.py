"""FBA 成本台账：候选、历史下限、批次与尝试的唯一读写入口。"""
from datetime import datetime, timedelta, timezone
import hashlib
import time

# 中国没有夏令时，用固定偏移而不是 zoneinfo：服务端的 Python 不带 tzdata 时，
# ZoneInfo("Asia/Shanghai") 会在导入阶段抛 ZoneInfoNotFoundError，整个员工被跳过。
SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")


def today():
    """核价日期：统一按北京时间算一天。"""
    return datetime.now(SHANGHAI).date().isoformat()


def business_key(merchant, marketplace, fnsku):
    return hashlib.sha256("|".join((str(merchant), str(marketplace), str(fnsku))).encode()).hexdigest()


def audit_days(store):
    """全部账号站点最近一次核价：键是 (紫鸟账号, marketplaceId)。"""
    return {(str(row["account"]), str(row["marketplace"])): row for row in store.all(
        "SELECT account, marketplace, audited_on, result FROM fba_cost_audit_day")}


def mark_audited(store, account, marketplace, day, result):
    """记一次核价；同一账号站点只留最近一次。result 用框架结果词 SUCCEEDED/FAILED/NEEDS_REVIEW。"""
    values = {"audited_on": str(day), "result": str(result), "updated_at": time.time()}
    existing = store.one(
        "SELECT id FROM fba_cost_audit_day WHERE account=? AND marketplace=?",
        (str(account), str(marketplace)))
    if existing:
        store.update("fba_cost_audit_day", existing["id"], **values)
    else:
        store.insert("fba_cost_audit_day", {
            "account": str(account), "marketplace": str(marketplace), **values})


def amazon_bindings(store):
    """启用的亚马逊紫鸟账号下的全部正数 sid，逐个接到智易飞目录的 marketplace_id。

    一个 ``(account, marketplace_id)`` 可能对应多条 sid；调用方按 marketplace_id
    去重后每个账号每个站点只生成一条明细。``marketplace`` 为空表示该 sid 在
    ``sid_link``/``amazon_store`` 里查不到站点，由调用方记原因后跳过，不回退账号平台。
    """
    return store.all(
        "SELECT b.browser_id AS account, CAST(b.sid AS INTEGER) AS sid, "
        "s.marketplace_id AS marketplace, s.marketplace AS marketplace_name "
        "FROM store_binding b "
        "JOIN store_info i ON i.shop_id=b.browser_id "
        "LEFT JOIN sid_link l ON CAST(l.positive_sid AS INTEGER)=CAST(b.sid AS INTEGER) "
        "LEFT JOIN amazon_store s ON s.sid=l.negative_sid "
        "WHERE i.expired=0 AND i.platform LIKE '亚马逊%' AND CAST(b.sid AS INTEGER)>0 "
        "ORDER BY b.browser_id, CAST(b.sid AS INTEGER)")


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
