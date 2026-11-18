"""第 1 波框架语义检查：明细任务、批次、处理阶段泵与唯一写入口。

用法：python verification/stage_model_check.py
本脚本只使用内存库和假 manager，不连接正式库、不启动服务。
"""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend" / "agent_platform"
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.database import Store  # noqa: E402
from agent_platform import workqueue as work  # noqa: E402

FAILURES = []
NOW = 1_700_000_000.0


def check(condition, message):
    if not condition:
        FAILURES.append(message)


class Settings:
    def __init__(self, values):
        self.values = values

    def read(self):
        return dict(self.values)


class Pool:
    def __init__(self, shops):
        self.shops = shops

    def shop_for(self, sid):
        if sid not in self.shops:
            raise ValueError(f"sid={sid} 在 store_binding 里没有绑定紫鸟账号")
        return self.shops[sid]


class Manager:
    def __init__(self, store, *, shops=None, concurrency=2):
        self.store = store
        self.now = NOW
        self.clock = lambda: self.now
        self.timing_settings = Settings({"detail_requeue_seconds": 5,
                                         "detail_timeout_seconds": 14400})
        self.queue_settings = Settings({"detail_concurrency": concurrency})
        self.pool = Pool(shops or {})
        self.accepting = True
        self.draining = False
        self.recovered = True
        self.submitted = []
        self.submit_error = None

    def submit_work(self, kind, inputs, **options):
        if self.submit_error is not None:
            raise self.submit_error
        self.submitted.append({"kind": kind, "inputs": inputs, **options})
        return len(self.submitted)

    def submit(self, *args, **kwargs):  # pull 任务的自动唤醒通道必须已删除
        raise AssertionError("不应通过任务提交唤醒处理阶段")


def new_manager(**kwargs):
    return Manager(Store(":memory:"), **kwargs)


def detail_of(manager, detail_id):
    return manager.store.one("SELECT * FROM detail_task WHERE id=?", (detail_id,))


def run_rows(manager, detail_id):
    return manager.store.all(
        "SELECT * FROM detail_run WHERE detail_task_id=? ORDER BY id", (detail_id,))


def test_notify(manager):
    first = work.notify(manager, "demo", "order-1", label="旧", sid="s1", payload={"n": 1})
    row = detail_of(manager, first)
    seq = row["queue_seq"]
    manager.now += 10
    again = work.notify(manager, "demo", "order-1", label="新", sid="s2", payload={"n": 2})
    row = detail_of(manager, again)
    check(first == again, "notify 必须幂等，同一业务键返回同一条明细")
    check(row["label"] == "新" and row["sid"] == "s2", "notify 应更新待跑明细的 label/sid")
    check(row["status"] == "QUEUED", "notify 不得改明细状态")
    check(row["queue_seq"] == seq, "notify 不得改队列位置")
    second = work.notify(manager, "demo", "order-2", label="第二", sid="s1", payload={})
    check(detail_of(manager, second)["queue_seq"] == seq + 1, "新明细应排在队尾")
    # RUNNING 的明细不接受拉取通知的内容覆盖。
    work.start(manager, second, "shopA")
    manager.submit_error = None
    work.notify(manager, "demo", "order-2", label="不该覆盖", sid="s9", payload={"x": 1})
    row = detail_of(manager, second)
    check(row["label"] == "第二" and row["sid"] == "s1", "运行中的明细不得被 notify 改写内容")
    work.finish(manager, work.batches(manager, second)[0]["id"], "SUCCEEDED", reason="通知检查结束")
    return first, second


def test_start_finish(manager):
    detail = work.notify(manager, "demo", "finish-1", label="完成", sid="s1")
    started = work.start(manager, detail, "shopA")
    row = detail_of(manager, detail)
    runs = run_rows(manager, detail)
    check(row["status"] == "RUNNING" and row["attempts"] == 1, "start 应置 RUNNING 并累加 attempts")
    check(row["shop_id"] == "shopA", "start 应写入领取时解析的 shop_id")
    check(len(runs) == 1 and runs[0]["status"] == "RUNNING", "start 必须新建 RUNNING 批次")
    check(runs[0]["checkpoint"] == "{}", "新批次默认确认点为空对象")
    work.finish(manager, started["run_id"], "SUCCEEDED", reason="完成", evidence={"k": 1})
    row, run = detail_of(manager, detail), run_rows(manager, detail)[0]
    check(row["status"] == "SUCCEEDED" and row["last_result"] == "SUCCEEDED",
          "finish 应同时写批次和明细最近结果")
    check(run["result"] == "SUCCEEDED" and run["finished_at"] is not None,
          "finish 应写批次结果与结束时间")
    check(json.loads(run["evidence"]) == {"k": 1}, "evidence 对象应存为 JSON 文本")
    try:
        work.finish(manager, started["run_id"], "FAILED", reason="重复")
    except ValueError:
        pass
    else:
        check(False, "已结束的批次不得再次结算")
    for result in ("FAILED", "NEEDS_REVIEW"):
        other = work.notify(manager, "demo", f"finish-{result}", label=result, sid="s1")
        started = work.start(manager, other, "shopA")
        work.finish(manager, started["run_id"], result, reason=f"原因 {result}")
        row = detail_of(manager, other)
        check(row["status"] == result and row["last_result"] == result,
              f"finish 应支持三态结果：{result}")
    for bad in ("BLOCKED", "WAITING", "UNKNOWN", "REQUEUED"):
        other = work.notify(manager, "demo", f"bad-{bad}", sid="s1")
        started = work.start(manager, other, "shopA")
        try:
            work.finish(manager, started["run_id"], bad)
        except ValueError:
            work.requeue(manager, started["run_id"], "非法结果检查后回队尾")
        else:
            check(False, f"明细结果不得接受 {bad}")


def test_requeue(manager):
    detail = work.notify(manager, "demo", "requeue-1", label="回队尾", sid="s1")
    started = work.start(manager, detail, "shopA")
    work.requeue(manager, started["run_id"], "登录未完成")
    row = detail_of(manager, detail)
    check(run_rows(manager, detail) == [], "requeue 必须删除该批次行")
    check(row["status"] == "QUEUED" and row["last_result"] == "", "requeue 不得写明细结果")
    check(row["requeue_count"] == 1, "requeue 应累加连续回队尾次数")
    check(row["reason"] == "登录未完成", "requeue 应记录原因")
    check(row["next_at"] == manager.now + 5, "requeue 应设置 next_at=now+detail_requeue_seconds")
    tail = manager.store.one("SELECT MAX(queue_seq) AS n FROM detail_task")["n"]
    check(row["queue_seq"] == tail, "requeue 后明细应回到队尾")
    check(all(item["id"] != detail for item in work.due(manager)), "未到 next_at 的明细不得被领取")
    manager.now += 5
    check(any(item["id"] == detail for item in work.due(manager)), "到 next_at 后明细应可再次领取")


def test_retry(manager):
    detail = work.notify(manager, "demo", "retry-1", label="重跑", sid="s1")
    try:
        work.retry(manager, detail)
    except ValueError:
        pass
    else:
        check(False, "待跑明细不得人工重跑")
    started = work.start(manager, detail, "shopA")
    work.finish(manager, started["run_id"], "FAILED", reason="失败")
    work.retry(manager, detail)
    row = detail_of(manager, detail)
    tail = manager.store.one("SELECT MAX(queue_seq) AS n FROM detail_task")["n"]
    check(row["status"] == "QUEUED" and row["queue_seq"] == tail, "人工重跑应放队尾")
    check(row["reason"] == "人工重跑" and row["next_at"] is None, "人工重跑应清空 next_at 并记原因")
    check(len(run_rows(manager, detail)) == 1, "人工重跑应保留旧批次")
    review = work.notify(manager, "demo", "retry-2", label="需人工", sid="s1")
    started = work.start(manager, review, "shopA")
    work.finish(manager, started["run_id"], "NEEDS_REVIEW", reason="需人工")
    work.retry(manager, review)
    check(detail_of(manager, review)["status"] == "QUEUED", "需人工明细允许人工重跑")


def test_interrupt_and_checkpoint(manager):
    detail = work.notify(manager, "demo", "interrupt-1", label="中断", sid="s1")
    started = work.start(manager, detail, "shopA")
    work.checkpoint(manager, started["run_id"], {"stage": "FRAMES", "task": {"n": 1}})
    head = manager.store.one("SELECT MIN(queue_seq) AS n FROM detail_task")["n"]
    work.interrupt(manager, detail, "服务重启，明细中断回队首")
    row, run = detail_of(manager, detail), run_rows(manager, detail)[0]
    check(run["status"] == "RUNNING" and run["interrupted_at"] is not None
          and run["finished_at"] is not None, "中断只打标记，不能写成结果")
    check(row["status"] == "QUEUED" and row["queue_seq"] == head - 1,
          "中断后明细应回队首（queue_seq = min-1）")
    check(row["next_at"] is None and row["last_result"] == "", "中断不是结果，不得写 last_result")
    resumed = work.start(manager, detail, "shopB")
    new_run = run_rows(manager, detail)[-1]
    check(new_run["checkpoint"] == run["checkpoint"],
          "中断后的新批次必须继承上一批确认点")
    check(resumed["run_id"] == new_run["id"], "start 应返回新批次")
    work.finish(manager, resumed["run_id"], "FAILED", reason="续跑仍失败")
    work.retry(manager, detail)
    manual = work.start(manager, detail, "shopB")
    manual_run = run_rows(manager, detail)[-1]
    check(manual_run["checkpoint"] == "{}", "人工重跑的新批次必须从空确认点开始")
    work.finish(manager, manual["run_id"], "SUCCEEDED", reason="重跑完成")


def test_pump(manager):
    shops = {"s1": "shopA", "s2": "shopA", "s3": "shopB", "s4": "shopC"}
    manager.pool = Pool(shops)
    ids = [work.notify(manager, "demo", f"pump-{index}", label=str(index), sid=sid)
           for index, sid in enumerate(("no-binding", "s1", "s2", "s3", "s4"))]
    started = work.tick(manager)
    running = work.running(manager)
    check(started == 2, f"pump 应按容量领取，实际 {started}")
    check(len(running) == 2 and len({row["shop_id"] for row in running}) == 2,
          "pump 必须同店串行、异店并行")
    check(work.tick(manager) == 0, "容量已满时 pump 不得继续领取")
    check(len(manager.submitted) == 2 and all(
        item["kind"] == "detail.run" for item in manager.submitted), "pump 只提交 detail.run")
    check(all(item.get("task_id") is None and item.get("retry_limit") == 0
              for item in manager.submitted), "detail.run 必须 task_id=NULL、不自动重试")
    check(detail_of(manager, ids[2])["status"] == "QUEUED", "同店第二条应继续排队")
    broken = detail_of(manager, ids[0])
    check(broken["status"] == "QUEUED" and broken["requeue_count"] == 1,
          "sid 解析失败应回队尾并累计次数")
    check("解析失败" in broken["reason"] and run_rows(manager, ids[0]) == [],
          "sid 解析失败应写可读原因且不产生批次")
    # 服务不接单时不领取。
    manager.accepting = False
    work.finish(manager, work.batches(manager, running[0]["id"])[0]["id"], "SUCCEEDED")
    before = len(manager.submitted)
    check(work.tick(manager) == 0 and len(manager.submitted) == before,
          "服务未接单时 pump 不得领取")
    manager.accepting = True
    check(work.tick(manager) == 1, "腾出容量后 pump 应继续领取")
    # 提交执行失败：撤销批次、不扣 attempts、回队尾。
    manager.accepting = True
    running = work.running(manager)
    work.finish(manager, work.batches(manager, running[0]["id"])[0]["id"], "SUCCEEDED")
    manager.submit_error = RuntimeError("提交失败")
    failed = work.notify(manager, "demo", "pump-submit-fail", label="失败", sid="s4")
    manager.now += 10
    work.tick(manager)
    row = detail_of(manager, failed)
    check(row["status"] == "QUEUED" and row["attempts"] == 0 and row["requeue_count"] == 1,
          "提交执行失败应回队尾且不扣 attempts")
    check(run_rows(manager, failed) == [], "提交执行失败不得保留批次")
    check("提交处理执行失败" in row["reason"], "提交执行失败应写可读原因")
    check(len(work.running(manager)) <= 2, "运行中明细不得超过全局容量")


def test_single_writer():
    writes = re.compile(r"(?i)\b(?:update|insert\s+into|delete\s+from)\s+detail_(?:task|run)\b")
    generic = re.compile(r"store\.(?:update|insert)\(\s*[\"']detail_(?:task|run)[\"']")
    for path in sorted(BACKEND.rglob("*.py")):
        if path.parent.name == "workqueue" and path.name == "repository.py":
            continue
        text = path.read_text(encoding="utf-8")
        check(not writes.search(text) and not generic.search(text),
              f"{path.relative_to(ROOT)} 不得直接写 detail_task/detail_run")
    writer = (BACKEND / "workqueue" / "repository.py").read_text(encoding="utf-8")
    check(bool(writes.search(writer)) and bool(generic.search(writer)),
          "workqueue/repository.py 应持有明细写入 SQL")


def test_forbidden():
    for path in sorted(BACKEND.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        relative = path.relative_to(ROOT)
        for word in ("settle_category", "claim_and_submit", "process_wake_failed",
                     "register_detail", "register_action"):
            check(word not in text, f"{relative} 出现禁止的旧路径词：{word}")
        check(not re.search(r"register\(\s*f?[\"'][^\"']*\.process[\"']", text),
              f"{relative} 仍注册 process 任务")
        if path.name != "store.py":
            check("work_item" not in text, f"{relative} 仍引用 work_item")
    for name in ("dispatch.py",):
        path = BACKEND / "workqueue" / name
        check(not path.exists() or not path.read_text(encoding="utf-8").strip(),
              f"已废弃的 workqueue/{name} 不得保留旧内容")
    path = BACKEND / "tasks" / "details.py"
    check(not path.exists() or not path.read_text(encoding="utf-8").strip(),
          "已废弃的 tasks/details.py 不得保留旧内容")
    for path in sorted((BACKEND / "workqueue").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for word in ("WAITING", "BLOCKED", "UNKNOWN"):
            check(word not in text, f"workqueue/{path.name} 不得把 {word} 当作结果")
    check(work.RESULTS == ("SUCCEEDED", "FAILED", "NEEDS_REVIEW"),
          "明细结果只能是 SUCCEEDED/FAILED/NEEDS_REVIEW")


def test_manifests_and_schema():
    keys = ("feedback", "claims", "fba", "erp_video")
    for key in keys:
        manifest = json.loads((BACKEND / "employees" / key / "manifest.json")
                              .read_text(encoding="utf-8-sig"))
        handlers = [task["handler"] for task in manifest["tasks"]]
        check(handlers and all(handler.endswith(".pull") for handler in handlers),
              f"{key} manifest 只能有拉取任务：{handlers}")
        check(all(".process" not in task.get("task_key", "") for task in manifest["tasks"]),
              f"{key} manifest 不得有 process 任务")
    for name in ("sqlite", "postgresql"):
        schema = (ROOT / "database" / name / "schema.sql").read_text(encoding="utf-8")
        check("CREATE TABLE IF NOT EXISTS detail_task" in schema, f"{name} schema 缺 detail_task")
        check("CREATE TABLE IF NOT EXISTS detail_run" in schema, f"{name} schema 缺 detail_run")
        check("CREATE TABLE IF NOT EXISTS work_item" not in schema,
              f"{name} schema 不得再建 work_item")
        block = schema.split("CREATE TABLE IF NOT EXISTS execution_info", 1)[1].split(");", 1)[0]
        check("task_id" in block and "task_id INTEGER NOT NULL" not in block
              and "task_id BIGINT NOT NULL" not in block,
              f"{name} execution_info.task_id 必须可空")


def test_loaded_tasks():
    from agent_platform.application import build_application
    from agent_platform.employees import load_employee_tasks

    store = Store(":memory:")
    manager, _scheduler = build_application(store, None)
    load_employee_tasks(manager)
    rows = store.all("SELECT employee_key,handler FROM task_info ORDER BY employee_key")
    handlers = sorted(row["handler"] for row in rows)
    check(handlers == ["claims.pull", "erp_video.pull", "fba.pull", "feedback.pull"],
          f"task_info 加载后只能有 4 个拉取任务，实际 {handlers}")
    check(not any(str(row["handler"]).endswith(".process") for row in rows),
          "task_info 不得有 process 任务")
    check(sorted(manager.jobs) == sorted([
        "claims.check", "claims.item", "claims.pull", "claims.report", "claims.submit",
        "erp_video.item", "erp_video.pick", "erp_video.pull", "erp_video.report",
        "fba.item", "fba.pull", "fba.readback", "fba.submit",
        "feedback.item", "feedback.pull", "video.generate"]), "handler 注册表不应含 process")
    info = {row[1]: row for row in store.connection.execute("PRAGMA table_info(execution_info)")}
    check(info["task_id"][3] == 0, "新建库 execution_info.task_id 必须可空")
    store.close()


def test_settle_idempotent():
    from agent_platform.queueing.service import QueueService

    service = QueueService(Store(":memory:"))
    detail = work.notify(service, "demo", "settle-1", label="结算", sid="")
    started = work.start(service, detail, "shopA")
    row = {"run_input": json.dumps({"detail_id": detail, "run_id": started["run_id"]})}
    service._settle_detail(row, "SUCCEEDED",
                           {"result": "SUCCEEDED", "reason": "完成", "evidence": {}}, None)
    service._settle_detail(row, "SUCCEEDED",
                           {"result": "SUCCEEDED", "reason": "完成", "evidence": {}}, None)
    check(work.get(service, detail)["status"] == "SUCCEEDED", "首次结算应写成功结果")
    check(len(work.batches(service, detail)) == 1, "重复结算不得新增批次")
    # 已回队尾、批次已删除时再结算，必须直接返回而不是进入全局 fault。
    second = work.notify(service, "demo", "settle-2", label="回队尾", sid="")
    requeued = work.start(service, second, "shopB")
    work.requeue(service, requeued["run_id"], "窗口未就绪")
    service._settle_detail(
        {"run_input": json.dumps({"detail_id": second, "run_id": requeued["run_id"]})},
        "FAILED", None, {"error": "late"})
    row = work.get(service, second)
    check(row["status"] == "QUEUED" and row["last_result"] == "",
          "批次已删除时结算必须幂等返回，不能写结果")
    # 已中断、明细回队首时再结算，同样不得改状态。
    third = work.notify(service, "demo", "settle-3", label="中断", sid="")
    interrupted = work.start(service, third, "shopC")
    work.interrupt(service, third, "服务停止")
    service._settle_detail(
        {"run_input": json.dumps({"detail_id": third, "run_id": interrupted["run_id"]})},
        "TIMEOUT", None, {"error": "late"})
    row = work.get(service, third)
    check(row["status"] == "QUEUED" and row["last_result"] == "",
          "已中断的明细不得被迟到的结算改成失败")


def main():
    manager = new_manager()
    test_notify(manager)
    test_start_finish(manager)
    test_requeue(manager)
    test_retry(manager)
    test_interrupt_and_checkpoint(manager)
    test_pump(new_manager())
    test_settle_idempotent()
    test_single_writer()
    test_forbidden()
    test_manifests_and_schema()
    test_loaded_tasks()
    if FAILURES:
        print("阶段模型检查失败：")
        for failure in FAILURES:
            print(" -", failure)
        return 1
    print("阶段模型检查通过：明细队列/批次/泵语义、唯一写入口与旧路径清理均符合方案")
    return 0


if __name__ == "__main__":
    sys.exit(main())
