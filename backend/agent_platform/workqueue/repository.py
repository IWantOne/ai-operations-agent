"""明细任务（detail_task）与批次（detail_run）的唯一 SQL 和状态写入口。

其他模块只能调用这里的函数；员工、queueing、pump、api 都不得直接改明细状态。
"""
import json

from ..logs.writer import LogWriter

STATUSES = ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "NEEDS_REVIEW")
RESULTS = ("SUCCEEDED", "FAILED", "NEEDS_REVIEW")


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须是非空文本")
    return value.strip()


def _evidence(value):
    if value in (None, ""):
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _journal(manager, action, content, level="INFO"):
    LogWriter(manager.store, "execution_log").write(action, content, level=level)


def _row(manager, detail_id):
    row = manager.store.one("SELECT * FROM detail_task WHERE id=?", (int(detail_id),))
    if row is None:
        raise KeyError(detail_id)
    return row


def _run(manager, run_id):
    row = manager.store.one("SELECT * FROM detail_run WHERE id=?", (int(run_id),))
    if row is None:
        raise KeyError(run_id)
    return row


def _next_seq(manager):
    return int(manager.store.one(
        "SELECT COALESCE(MAX(queue_seq),0)+1 AS n FROM detail_task")["n"])


def find(manager, employee_key, business_key):
    return manager.store.one(
        "SELECT * FROM detail_task WHERE employee_key=? AND business_key=?",
        (str(employee_key), str(business_key)))


def notify(manager, employee_key, business_key, *, label="", sid="", payload=None):
    """登记或更新一条明细；运行中的明细不接受内容更新，已存在的明细不改状态和队列位置。"""
    employee_key = _text(str(employee_key), "employee_key")
    business_key = _text(str(business_key), "business_key")
    label = str(label or business_key)
    sid = str(sid or "")
    data = json.dumps(payload or {}, ensure_ascii=False)
    now = manager.clock()
    with manager.store.transaction():
        existing = find(manager, employee_key, business_key)
        if existing is not None:
            if existing["status"] != "RUNNING":
                manager.store.update("detail_task", existing["id"], label=label, sid=sid,
                                     payload=data, updated_at=now)
            return existing["id"]
        detail_id = manager.store.insert("detail_task", {
            "employee_key": employee_key, "business_key": business_key, "label": label,
            "sid": sid, "shop_id": "", "payload": data, "status": "QUEUED",
            "queue_seq": _next_seq(manager), "attempts": 0, "last_result": "", "reason": "",
            "requeue_count": 0, "next_at": None, "created_at": now, "updated_at": now,
        })
        _journal(manager, "detail_queued", {
            "detail_id": detail_id, "employee_key": employee_key,
            "business_key": business_key, "label": label})
        return detail_id


def discard(manager, employee_key, business_key):
    """员工重置为新单时，明细和它的全部批次一起删除。"""
    with manager.store.transaction():
        row = find(manager, employee_key, business_key)
        if row is None:
            return
        manager.store.execute("DELETE FROM detail_run WHERE detail_task_id=?", (row["id"],))
        manager.store.execute("DELETE FROM detail_task WHERE id=?", (row["id"],))


def get(manager, detail_id):
    return manager.store.one("SELECT * FROM detail_task WHERE id=?", (int(detail_id),))


def batch(manager, run_id):
    return manager.store.one("SELECT * FROM detail_run WHERE id=?", (int(run_id),))


def batches(manager, detail_id):
    return manager.store.all(
        "SELECT * FROM detail_run WHERE detail_task_id=? ORDER BY id DESC", (int(detail_id),))


def counts(manager):
    return manager.store.all(
        "SELECT employee_key,status,count(1) AS total FROM detail_task "
        "GROUP BY employee_key,status ORDER BY employee_key,status")


def queued(manager, employee_key=None, limit=200):
    if employee_key is None:
        return manager.store.all(
            "SELECT * FROM detail_task WHERE status='QUEUED' ORDER BY queue_seq LIMIT ?",
            (int(limit),))
    return manager.store.all(
        "SELECT * FROM detail_task WHERE employee_key=? AND status='QUEUED' "
        "ORDER BY queue_seq LIMIT ?", (str(employee_key), int(limit)))


def running(manager, employee_key=None):
    where, params = "d.status='RUNNING'", []
    if employee_key is not None:
        where += " AND d.employee_key=?"
        params.append(str(employee_key))
    return manager.store.all(
        "SELECT d.*,r.id AS run_id,r.started_at AS started_at,r.execution_id AS execution_id "
        "FROM detail_task d LEFT JOIN detail_run r ON r.id=("
        " SELECT id FROM detail_run WHERE detail_task_id=d.id AND status='RUNNING'"
        " ORDER BY id DESC LIMIT 1) "
        f"WHERE {where} ORDER BY r.started_at,d.id", tuple(params))


def due(manager):
    """当前可领取的待跑明细：全局按 queue_seq，next_at 到期才领。"""
    return manager.store.all(
        "SELECT * FROM detail_task WHERE status='QUEUED' "
        "AND (next_at IS NULL OR next_at<=?) ORDER BY queue_seq", (manager.clock(),))


def process(manager, employee_key):
    """处理阶段读模型：计数、运行名单、待跑队列。"""
    summary = {status: 0 for status in STATUSES}
    for row in manager.store.all(
            "SELECT status,count(1) AS total FROM detail_task WHERE employee_key=? "
            "GROUP BY status", (str(employee_key),)):
        summary[row["status"]] = int(row["total"])
    running_rows = [{
        "id": row["id"], "business_key": row["business_key"], "label": row["label"],
        "started_at": row["started_at"], "run_id": row["run_id"],
        "shop_id": row["shop_id"],
    } for row in running(manager, employee_key)]
    queue_rows = [{
        "id": row["id"], "business_key": row["business_key"], "label": row["label"],
        "status": row["status"], "queue_seq": row["queue_seq"],
        "attempts": row["attempts"], "requeue_count": row["requeue_count"],
        "reason": row["reason"], "updated_at": row["updated_at"],
    } for row in queued(manager, employee_key)]
    return {"employee_key": str(employee_key), "counts": summary,
            "running": running_rows, "queue": queue_rows}


def start(manager, detail_id, shop_id):
    """事务内 QUEUED → RUNNING、attempts+1、新建 RUNNING 批次。

    上一批次是中断（interrupted_at 非空）时，新批次继承它的确认点；人工重跑从空确认点开始。
    """
    now = manager.clock()
    with manager.store.transaction():
        row = _row(manager, detail_id)
        if row["status"] != "QUEUED":
            raise ValueError("明细不在待跑队列，不能开始运行")
        if str(shop_id or "") and manager.store.one(
                "SELECT id FROM detail_task WHERE status='RUNNING' AND shop_id=? AND id<>?",
                (str(shop_id), int(detail_id))):
            raise ValueError(f"店铺 {shop_id} 已有运行中的明细，不能同时领取两条")
        previous = manager.store.one(
            "SELECT checkpoint,interrupted_at FROM detail_run WHERE detail_task_id=? "
            "ORDER BY id DESC LIMIT 1", (int(detail_id),))
        checkpoint = (previous["checkpoint"] if previous and previous["interrupted_at"] is not None
                      else "{}")
        changed = manager.store.execute(
            "UPDATE detail_task SET status='RUNNING',shop_id=?,attempts=attempts+1,"
            "reason='',next_at=NULL,updated_at=? WHERE id=? AND status='QUEUED'",
            (str(shop_id or ""), now, int(detail_id)))
        if changed != 1:
            raise ValueError("明细已被其他处理者领取")
        run_id = manager.store.insert("detail_run", {
            "detail_task_id": int(detail_id), "status": "RUNNING", "started_at": now,
            "result": "", "reason": "", "evidence": "", "checkpoint": checkpoint,
        })
        _journal(manager, "detail_started", {
            "detail_id": int(detail_id), "run_id": run_id,
            "employee_key": row["employee_key"], "business_key": row["business_key"],
            "shop_id": str(shop_id or "")})
        return {
            "detail_id": int(detail_id), "run_id": run_id,
            "employee_key": row["employee_key"], "business_key": row["business_key"],
            "label": row["label"], "sid": row["sid"], "shop_id": str(shop_id or ""),
            "payload": json.loads(row["payload"] or "{}"),
        }


def attach(manager, run_id, execution_id):
    """记录批次对应的执行记录 id；只写 detail_run。"""
    run = _run(manager, run_id)
    manager.store.update("detail_run", run["id"], execution_id=int(execution_id))


def finish(manager, run_id, result, *, reason="", evidence="", checkpoint=None):
    """写批次与明细的终态；结果只能是三种业务结论。"""
    if result not in RESULTS:
        raise ValueError(f"明细结果必须是 {'/'.join(RESULTS)}：{result!r}")
    now = manager.clock()
    with manager.store.transaction():
        run = _run(manager, run_id)
        if run["status"] != "RUNNING" or run["finished_at"] is not None:
            raise ValueError("批次已经结束，不能再次结算")
        changes = {"status": result, "finished_at": now, "result": result,
                   "reason": str(reason or ""), "evidence": _evidence(evidence)}
        if checkpoint is not None:
            changes["checkpoint"] = json.dumps(checkpoint, ensure_ascii=False)
        manager.store.update("detail_run", run["id"], **changes)
        manager.store.update("detail_task", run["detail_task_id"], status=result,
                             last_result=result, reason=str(reason or ""), next_at=None,
                             updated_at=now)
        _journal(manager, "detail_finished", {
            "detail_id": run["detail_task_id"], "run_id": run["id"], "result": result,
            "reason": str(reason or ""), "execution_id": run["execution_id"]})


def requeue(manager, run_id, reason):
    """窗口/登录未就绪：删除该批次行，明细回队尾并推迟再领。"""
    now = manager.clock()
    with manager.store.transaction():
        run = _run(manager, run_id)
        if run["status"] != "RUNNING" or run["finished_at"] is not None:
            raise ValueError("批次不在运行中，不能回队尾")
        row = _row(manager, run["detail_task_id"])
        manager.store.execute("DELETE FROM detail_run WHERE id=?", (run["id"],))
        manager.store.update("detail_task", row["id"], status="QUEUED",
                             queue_seq=_next_seq(manager),
                             requeue_count=int(row["requeue_count"] or 0) + 1,
                             next_at=now + float(
                                 manager.timing_settings.read()["detail_requeue_seconds"]),
                             reason=str(reason or ""), updated_at=now)
        _journal(manager, "detail_requeued", {
            "detail_id": row["id"], "run_id": run["id"],
            "employee_key": row["employee_key"], "business_key": row["business_key"],
            "requeue_count": int(row["requeue_count"] or 0) + 1,
            "reason": str(reason or ""), "execution_id": run["execution_id"]})


def requeue_detail(manager, detail_id, reason):
    """尚未开始运行就失败（sid 解析/提交失败）：明细回队尾，不产生批次。"""
    now = manager.clock()
    with manager.store.transaction():
        row = _row(manager, detail_id)
        if row["status"] != "QUEUED":
            raise ValueError("明细不在待跑队列，不能回队尾")
        manager.store.update("detail_task", row["id"], queue_seq=_next_seq(manager),
                             requeue_count=int(row["requeue_count"] or 0) + 1,
                             next_at=now + float(
                                 manager.timing_settings.read()["detail_requeue_seconds"]),
                             reason=str(reason or ""), updated_at=now)
        _journal(manager, "detail_requeued", {
            "detail_id": row["id"], "employee_key": row["employee_key"],
            "business_key": row["business_key"],
            "requeue_count": int(row["requeue_count"] or 0) + 1,
            "reason": str(reason or "")})


def abort(manager, run_id, reason):
    """已建批次但提交执行失败：撤销这次开始，明细回队尾且不扣 attempts。"""
    now = manager.clock()
    with manager.store.transaction():
        run = _run(manager, run_id)
        if run["status"] != "RUNNING" or run["finished_at"] is not None:
            raise ValueError("批次不在运行中，不能撤销")
        row = _row(manager, run["detail_task_id"])
        manager.store.execute("DELETE FROM detail_run WHERE id=?", (run["id"],))
        manager.store.update("detail_task", row["id"], status="QUEUED",
                             queue_seq=_next_seq(manager),
                             attempts=max(0, int(row["attempts"] or 0) - 1),
                             requeue_count=int(row["requeue_count"] or 0) + 1,
                             next_at=now + float(
                                 manager.timing_settings.read()["detail_requeue_seconds"]),
                             reason=str(reason or ""), updated_at=now)
        _journal(manager, "detail_requeued", {
            "detail_id": row["id"], "run_id": run["id"],
            "employee_key": row["employee_key"], "business_key": row["business_key"],
            "requeue_count": int(row["requeue_count"] or 0) + 1,
            "reason": str(reason or "")})


def interrupt(manager, detail_id, reason):
    """中断不是结果：批次打 interrupted_at，明细回队首，保留确认点。"""
    now = manager.clock()
    with manager.store.transaction():
        row = _row(manager, detail_id)
        if row["status"] != "RUNNING":
            raise ValueError("明细不在运行中，不能标记中断")
        for run in manager.store.all(
                "SELECT id,execution_id FROM detail_run WHERE detail_task_id=? "
                "AND status='RUNNING' AND finished_at IS NULL", (row["id"],)):
            manager.store.update("detail_run", run["id"], finished_at=now,
                                 interrupted_at=now, reason=str(reason or ""))
        head = int(manager.store.one(
            "SELECT COALESCE(MIN(queue_seq),0)-1 AS n FROM detail_task")["n"])
        manager.store.update("detail_task", row["id"], status="QUEUED", queue_seq=head,
                             next_at=None, reason=str(reason or ""), updated_at=now)
        _journal(manager, "detail_interrupted", {
            "detail_id": row["id"], "employee_key": row["employee_key"],
            "business_key": row["business_key"], "reason": str(reason or "")},
            level="WARNING")


def recover(manager):
    """服务重启：运行中的明细批次打中断标记，明细全部回队首。"""
    rows = manager.store.all("SELECT id FROM detail_task WHERE status='RUNNING' ORDER BY id")
    for row in rows:
        interrupt(manager, row["id"], "服务重启，明细中断回队首")
    return len(rows)


def retry(manager, detail_id):
    """人工重跑：仅失败/需人工；放队尾，下一次运行新建批次。"""
    now = manager.clock()
    with manager.store.transaction():
        row = _row(manager, detail_id)
        if row["status"] not in {"FAILED", "NEEDS_REVIEW"}:
            raise ValueError("只有失败或需人工的明细可以重跑")
        manager.store.update("detail_task", row["id"], status="QUEUED",
                             queue_seq=_next_seq(manager), next_at=None,
                             requeue_count=0, reason="人工重跑", updated_at=now)
        _journal(manager, "detail_retry_requested", {
            "detail_id": row["id"], "employee_key": row["employee_key"],
            "business_key": row["business_key"]})


def checkpoint(manager, run_id, value):
    run = _run(manager, run_id)
    if run["status"] != "RUNNING" or run["finished_at"] is not None:
        raise ValueError("批次不在运行中，不能写确认点")
    manager.store.update("detail_run", run["id"],
                         checkpoint=json.dumps(value, ensure_ascii=False))


def checkpoint_of(manager, run_id):
    run = _run(manager, run_id)
    try:
        value = json.loads(run["checkpoint"] or "{}")
    except (TypeError, ValueError):
        raise ValueError(f"批次 {run_id} 的确认点不是 JSON") from None
    return value if isinstance(value, dict) else {}
