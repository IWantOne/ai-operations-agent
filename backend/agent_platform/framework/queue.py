"""明细队列：detail_task / detail_run 的唯一状态写入口（spec §2）。

这里只写事实：谁在跑、跑了几轮、下一条什么时候能领；结果词表在 results.py，窗口/员工/调度不归本模块。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import time
from typing import Any, Callable, Literal, NamedTuple

from .results import Failed, NeedsReview, Result, Succeeded

# 表结构写在常量里：测试夹具与后续迁移共用同一份定义，避免两处各写一遍。
SCHEMA = """
CREATE TABLE IF NOT EXISTS detail_task (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_key TEXT NOT NULL,
    business_key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    sid TEXT NOT NULL DEFAULT '',
    shop_id TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'QUEUED',
    queue_seq INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_result TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    window_waits INTEGER NOT NULL DEFAULT 0,
    window_streak INTEGER NOT NULL DEFAULT 0,          -- 连续 WINDOW 回队尾次数：决定退避档位
    last_worker_reason TEXT NOT NULL DEFAULT '',       -- 最近一次员工原因；借窗失败不覆盖
    worker_reason_streak INTEGER NOT NULL DEFAULT 0,   -- 连续同员工原因的 WINDOW 次数
    transient_rounds INTEGER NOT NULL DEFAULT 0,       -- 历史字段：Transient 已改为当场重试，不再回队尾
    auto_retries INTEGER NOT NULL DEFAULT 0,           -- 员工 WindowNotReady 次数：到 8 转 NEEDS_REVIEW
    dirty INTEGER NOT NULL DEFAULT 0,
    round_start_run_id INTEGER NOT NULL DEFAULT 0,  -- 本轮起点批次：_start 只继承 id 大于它的批次
    next_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(employee_key, business_key)
);
CREATE INDEX IF NOT EXISTS detail_task_queue ON detail_task(status, next_at, queue_seq);
CREATE INDEX IF NOT EXISTS detail_task_employee ON detail_task(employee_key, status);

CREATE TABLE IF NOT EXISTS detail_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    detail_task_id INTEGER NOT NULL REFERENCES detail_task(id),
    status TEXT NOT NULL DEFAULT 'RUNNING',
    started_at REAL NOT NULL,
    finished_at REAL,
    interrupted_at REAL,
    result TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    checkpoint TEXT NOT NULL DEFAULT '{}',
    step TEXT NOT NULL DEFAULT '',
    step_started_at REAL,
    steps_done TEXT NOT NULL DEFAULT '[]',
    execution_id INTEGER
);
CREATE INDEX IF NOT EXISTS detail_run_task ON detail_run(detail_task_id, id);
"""
QUEUED = "QUEUED"
RUNNING = "RUNNING"
SUCCEEDED = "SUCCEEDED"
FAILED = "FAILED"
NEEDS_REVIEW = "NEEDS_REVIEW"
INTERRUPTED = "INTERRUPTED"
REQUEUED = "REQUEUED"

# 临时故障（Transient）回队尾：60/300/900 秒后重试，之后固定 900 秒；不设次数上限，不判失败。
TRANSIENT_DELAYS = (60, 300, 900)
# WINDOW 回队尾的退避：第 1/2/3 次 30/60/120 秒，之后固定 300 秒。
# 次数上限由 settings.timing.AUTO_RETRY_LIMIT（8）统一管，只用于员工 WindowNotReady。
WINDOW_DELAYS = (30, 60, 120)
WINDOW_MAX_DELAY = 300

def _window_delay(streak: int) -> float:
    return WINDOW_DELAYS[streak - 1] if streak <= len(WINDOW_DELAYS) else WINDOW_MAX_DELAY

@dataclass(frozen=True)
class Claim:
    """一次领到的执行：明细 + 批次 + 员工跑这一条需要的东西。"""

    detail_id: int
    run_id: int
    sid: str
    business_key: str
    payload: dict
    employee: str


class NotifyResult(NamedTuple):
    """notify 的明细结果：detail_id + 本次归类（new / requeued / unchanged）。"""
    detail_id: int
    outcome: Literal["new", "requeued", "unchanged"]


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _load(text: str) -> Any:
    return json.loads(text)


class DetailQueue:
    """明细队列。store 只需提供 execute/one/all/insert/update。"""

    def __init__(self, store: Any, clock: Callable[[], float] = time.time) -> None:
        self.store, self.clock = store, clock
        # settings.timing 经 logs 依赖 database，database 又导入本模块；构造时再取，避开启动期循环。
        from ..settings.timing import AUTO_RETRY_LIMIT
        self.auto_retry_limit = int(AUTO_RETRY_LIMIT)

    # ---------- 通知 ----------

    def notify(self, employee: str, business_key: str, *, sid: str, payload: dict) -> int:
        """原有入口：只返回 detail_id；需要知道本次归类时用 notify_result。"""
        return self.notify_result(employee, business_key, sid=sid, payload=payload).detail_id

    def notify_result(self, employee: str, business_key: str, *,
                      sid: str, payload: dict) -> NotifyResult:
        """同 notify，额外返回本次归类：新建 / 成功过且数据变了 / 已存在。"""
        now = self.clock()
        row = self.store.one(
            "SELECT * FROM detail_task WHERE employee_key=? AND business_key=?",
            (employee, business_key))
        if row is None:
            return NotifyResult(int(self.store.insert("detail_task", {
                "employee_key": employee, "business_key": business_key, "sid": sid,
                "payload": _dump(payload), "status": QUEUED, "queue_seq": self._tail(),
                "created_at": now, "updated_at": now})), "new")

        detail_id = int(row["id"])
        changed = _dump(payload) != row["payload"]
        if not changed and row["status"] in (QUEUED, RUNNING):
            return NotifyResult(detail_id, "unchanged")
        fields: dict[str, Any] = {"payload": _dump(payload), "sid": sid, "updated_at": now}
        outcome: Literal["requeued", "unchanged"] = "unchanged"
        if row["status"] == SUCCEEDED and changed:
            # 成功过的明细收到新数据：算新的一轮，计数清零，确认点不继承。
            outcome = "requeued"
            fields.update(status=QUEUED, queue_seq=self._tail(), attempts=0, window_waits=0,
                          window_streak=0, worker_reason_streak=0, last_worker_reason="",
                          transient_rounds=0, auto_retries=0, dirty=0, next_at=None, shop_id="",
                          outcome="", round_start_run_id=self._last_run_id(row["id"]))
        elif row["status"] == RUNNING:
            # 跑的时候数据变了：这次结果只算旧的，跑完再入一次队尾。
            fields["dirty"] = 1
        # 其余（QUEUED / FAILED / NEEDS_REVIEW）只更新数据，不自动重跑。
        self.store.update("detail_task", detail_id, **fields)
        return NotifyResult(detail_id, outcome)

    # ---------- 领取 ----------

    def claim(self, limit: int, shop_of: Callable[[str], str],
              employees: set[str] | None = None, *,
              window_blocked: Callable[[str, int], str | None] | None = None,
              window_employees: set[str] | None = None) -> list[Claim]:
        """从队首取：全局 RUNNING ≤ limit；同一 shop 最多 1 条；跳过 next_at 未到的。
           employees 给定时只领这些员工的明细，其余原样留在 QUEUED。
           window_blocked 给出时，要借窗的员工先过窗口判定：容量满、同店占用、
           OPENING/CLOSING 都原地跳过——不动 queue_seq/next_at、不建 detail_run、
           不加 attempts、不计任何次数；窗口空出后仍按原 queue_seq 先领。
           取到即 QUEUED→RUNNING、attempts+1、新建 detail_run(RUNNING)。"""
        now = self.clock()
        if employees is not None and not employees:
            return []
        running = int(self.store.one(
            "SELECT count(1) AS n FROM detail_run WHERE status=?", (RUNNING,))["n"])
        remaining = int(limit) - running
        if remaining <= 0:
            return []
        taken = {r["shop_id"] for r in self.store.all(
            "SELECT shop_id FROM detail_task WHERE status=? AND shop_id<>''", (RUNNING,))}
        sql = "SELECT * FROM detail_task WHERE status=? AND (next_at IS NULL OR next_at<=?)"
        params: list[Any] = [QUEUED, now]
        if employees is not None:
            sql += f" AND employee_key IN ({','.join('?' for _ in employees)})"
            params.extend(sorted(employees))
        candidates = self.store.all(sql + " ORDER BY queue_seq, id", tuple(params))
        claims: list[Claim] = []
        reserved = 0
        for row in candidates:
            if len(claims) >= remaining:
                break
            try:
                shop_id = shop_of(row["sid"])
            except Exception as exc:
                # sid 解析失败只影响这一条：不建批次，按 WINDOW 回队尾，接着领后面的。
                streak = int(row["window_streak"]) + 1
                self._back_to_queue(row, reason=str(exc), now=now, window_streak=streak,
                                    window_waits=int(row["window_waits"]) + 1,
                                    worker_reason_streak=int(row["worker_reason_streak"]),
                                    transient_rounds=int(row["transient_rounds"]),
                                    auto_retries=int(row["auto_retries"]),
                                    next_at=now + _window_delay(streak))
                continue
            if shop_id in taken:
                continue
            needs_window = window_employees is None or row["employee_key"] in window_employees
            if needs_window and window_blocked is not None:
                if window_blocked(shop_id, reserved):
                    continue
                reserved += 1
            taken.add(shop_id)
            claims.append(Claim(detail_id=int(row["id"]), run_id=self._start(row, shop_id, now),
                                sid=row["sid"], business_key=row["business_key"],
                                payload=_load(row["payload"]), employee=row["employee_key"]))
        return claims

    def _start(self, row: dict, shop_id: str, now: float) -> int:
        previous = self.store.one(
            "SELECT checkpoint FROM detail_run WHERE detail_task_id=? AND id>? "
            "AND checkpoint<>'{}' ORDER BY id DESC LIMIT 1",
            (row["id"], int(row["round_start_run_id"])))
        self.store.update("detail_task", row["id"], status=RUNNING, shop_id=shop_id,
                          attempts=int(row["attempts"]) + 1, next_at=None, updated_at=now)
        return int(self.store.insert("detail_run", {
            "detail_task_id": int(row["id"]), "status": RUNNING, "started_at": now,
            "checkpoint": previous["checkpoint"] if previous else "{}"}))  # 接着本轮确认点

    # ---------- 结算 ----------

    def finish(self, run_id: int, result: Result, *,
               auto_retries: int | None = None) -> None:
        if not isinstance(result, (Succeeded, Failed, NeedsReview)):
            raise TypeError(f"结果只能是 Succeeded/Failed/NeedsReview，收到 {type(result).__name__}")
        run = self._run(run_id)
        detail = self._detail(run["detail_task_id"])
        now = self.clock()
        if isinstance(result, Succeeded):
            status, reason = SUCCEEDED, ""
        elif isinstance(result, Failed):
            status, reason = FAILED, result.reason
        else:
            status, reason = NEEDS_REVIEW, result.reason
        self.store.update("detail_run", run["id"], status=status, result=status,
                          outcome=result.outcome, reason=reason, evidence=result.evidence,
                          finished_at=now)
        fields: dict[str, Any] = {"last_result": status, "outcome": result.outcome,
                                  "reason": reason, "status": status,
                                  "shop_id": "", "next_at": None, "window_streak": 0,
                                  "worker_reason_streak": 0, "updated_at": now}
        if auto_retries is not None:
            fields["auto_retries"] = int(auto_retries)
        elif isinstance(result, Succeeded):
            fields["auto_retries"] = 0
        if int(detail["dirty"]):
            fields.update(status=QUEUED, queue_seq=self._tail(), attempts=0, window_waits=0,
                          window_streak=0, worker_reason_streak=0, transient_rounds=0,
                          auto_retries=0, dirty=0, outcome="")
        self.store.update("detail_task", detail["id"], **fields)

    def requeue(self, run_id: int, *, kind: Literal["WINDOW", "RESOURCE", "TRANSIENT",
                                                    "RATE_LIMIT"],
                reason: str, worker: bool = True, delay: float | None = None) -> None:
        run = self._run(run_id)
        detail = self._detail(run["detail_task_id"])
        now = self.clock()
        if kind == "WINDOW":
            streak = int(detail["window_streak"]) + 1
            reason = reason if worker else f"借窗未成功：{reason}"
            same = worker and reason == str(detail["last_worker_reason"])
            worker_streak = (int(detail["worker_reason_streak"]) + 1 if same else 1) if worker \
                else int(detail["worker_reason_streak"])
            retries = int(detail["auto_retries"]) + (1 if worker else 0)
            if worker and retries >= self.auto_retry_limit:
                # 员工窗口/登录问题累计到总预算：不再回队尾，转人工。
                self.finish(run["id"], NeedsReview(
                    f"自动重试 {self.auto_retry_limit} 次仍失败：{reason}"), auto_retries=retries)
                return
            self._back_to_queue(detail, reason=reason, now=now, window_streak=streak,
                                window_waits=int(detail["window_waits"]) + 1,
                                worker_reason_streak=worker_streak,
                                transient_rounds=int(detail["transient_rounds"]),
                                auto_retries=retries,
                                next_at=now + _window_delay(streak),
                                last_worker_reason=reason if worker else None)
        elif kind == "RESOURCE":
            self._back_to_queue(detail, reason=reason, now=now,
                                window_waits=int(detail["window_waits"]),
                                window_streak=int(detail["window_streak"]),
                                worker_reason_streak=0,
                                transient_rounds=int(detail["transient_rounds"]),
                                auto_retries=int(detail["auto_retries"]), next_at=None)
        elif kind == "TRANSIENT":
            rounds = int(detail["transient_rounds"]) + 1
            delay = (TRANSIENT_DELAYS[rounds - 1] if rounds <= len(TRANSIENT_DELAYS)
                     else TRANSIENT_DELAYS[-1])
            self._back_to_queue(detail, reason=reason, now=now,
                                window_waits=int(detail["window_waits"]),
                                window_streak=int(detail["window_streak"]),
                                worker_reason_streak=0, transient_rounds=rounds,
                                auto_retries=int(detail["auto_retries"]),
                                next_at=now + delay)
        elif kind == "RATE_LIMIT":
            # 限流由调用方给下一次时间；这里不写死分钟数。
            wait = max(0.0, float(delay or 0))
            self._back_to_queue(detail, reason=reason, now=now,
                                window_waits=int(detail["window_waits"]),
                                window_streak=int(detail["window_streak"]),
                                worker_reason_streak=0,
                                transient_rounds=int(detail["transient_rounds"]),
                                auto_retries=int(detail["auto_retries"]),
                                next_at=now + wait)
        else:
            raise ValueError("回队尾种类只能是 WINDOW/RESOURCE/TRANSIENT/RATE_LIMIT，收到 " + str(kind))
        self.store.update("detail_run", run["id"], status=REQUEUED, reason=reason)

    def _back_to_queue(self, detail: dict, *, reason: str, now: float, window_waits: int,
                       window_streak: int, worker_reason_streak: int, transient_rounds: int,
                       auto_retries: int, next_at: float | None,
                       last_worker_reason: str | None = None) -> None:
        """回队尾：只改明细事实（含计数与原因），批次归调用方处理。"""
        self.store.update("detail_task", detail["id"], status=QUEUED, reason=reason,
                          outcome="",
                          window_waits=window_waits, window_streak=window_streak,
                          worker_reason_streak=worker_reason_streak,
                          last_worker_reason=(detail["last_worker_reason"]
                                              if last_worker_reason is None else last_worker_reason),
                          transient_rounds=transient_rounds, auto_retries=auto_retries,
                          next_at=next_at,
                          queue_seq=self._tail(), dirty=0, shop_id="", updated_at=now)

    def rerun(self, detail_id: int) -> None:
        detail = self._detail(detail_id)
        if detail["status"] not in (FAILED, NEEDS_REVIEW):
            raise ValueError(f"只有 FAILED/NEEDS_REVIEW 可以重跑，当前 {detail['status']}")
        self._drop_submitted(detail)
        # 旧批次保留：谁重跑、什么时候重跑都还在档上。
        self.store.update("detail_task", detail["id"], status=QUEUED, queue_seq=self._tail(),
                          attempts=0, window_waits=0, window_streak=0, worker_reason_streak=0,
                          last_worker_reason="", transient_rounds=0, auto_retries=0, dirty=0,
                          outcome="", next_at=None, shop_id="", updated_at=self.clock())

    def _drop_submitted(self, detail: dict) -> None:
        """人工已核对：下次继承的确认点去掉 _submitted / _confirmed，允许再次提交。"""
        inherited = self.store.one(
            "SELECT id, checkpoint FROM detail_run WHERE detail_task_id=? AND id>? "
            "AND checkpoint<>'{}' ORDER BY id DESC LIMIT 1",
            (detail["id"], int(detail["round_start_run_id"])))
        if inherited is None:
            return
        value = _load(inherited["checkpoint"])
        if value.pop("_submitted", None) is None:
            return
        value.pop("_confirmed", None)
        self.store.update("detail_run", inherited["id"], checkpoint=_dump(value))

    # ---------- 确认点与恢复 ----------

    def checkpoint(self, run_id: int, value: dict) -> None:
        self.store.update("detail_run", self._run(run_id)["id"], checkpoint=_dump(value))

    def step(self, run_id: int, key: str) -> None:
        """把当前步骤和开始时间写进批次；steps_done 保留每一步第一次开始时间。"""
        key = str(key or "").strip()
        if not key:
            raise ValueError("step key 不能为空")
        run = self._run(run_id)
        now = self.clock()
        done = _load(run["steps_done"]) if run.get("steps_done") else []
        if not isinstance(done, list):
            done = []
        if not any(isinstance(item, dict) and item.get("key") == key for item in done):
            done.append({"key": key, "started_at": now})
        values = {"step": key, "steps_done": _dump(done)}
        if run.get("step") != key or run.get("step_started_at") is None:
            values["step_started_at"] = now
        self.store.update("detail_run", run["id"], **values)

    def checkpoint_of(self, detail_id: int) -> dict:
        row = self.store.one(
            "SELECT checkpoint FROM detail_run WHERE detail_task_id=? ORDER BY id DESC LIMIT 1",
            (int(detail_id),))
        return _load(row["checkpoint"]) if row else {}

    def recover(self) -> int:
        runs = self.store.all("SELECT * FROM detail_run WHERE status=? ORDER BY id", (RUNNING,))
        if not runs:
            return 0
        now = self.clock()
        head = self._head(len(runs))
        for offset, run in enumerate(runs):
            # 中断不是结果：批次留痕，明细回队首，接着上次确认点跑。
            self.store.update("detail_run", run["id"], status=INTERRUPTED, interrupted_at=now)
            self.store.update("detail_task", run["detail_task_id"], status=QUEUED,
                              queue_seq=head + offset, shop_id="", dirty=0, next_at=None,
                              updated_at=now)
        return len(runs)

    # ---------- 页面 ----------

    def page(self, employee: str, *, statuses: tuple[str, ...], outcome: str = "",
             offset: int = 0, limit: int = 50) -> dict:
        """按员工、状态分页读明细，供员工页列表用；不套快照 attention 的全局 500 条上限。"""
        where = ["employee_key=?", f"status IN ({','.join('?' for _ in statuses)})"]
        params: list[Any] = [employee, *statuses]
        if outcome:
            where.append("outcome=?")
            params.append(outcome)
        condition = " AND ".join(where)
        total = int(self.store.one(
            f"SELECT COUNT(1) AS n FROM detail_task WHERE {condition}", tuple(params))["n"])
        rows = self.store.all(
            f"SELECT * FROM detail_task WHERE {condition} "
            "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
            (*params, int(limit), int(offset)))
        return {"items": self._with_run([self._brief(row) for row in rows]), "total": total}

    def snapshot(self, employee: str | None = None) -> dict:
        scope, params = ("employee_key=?", (employee,)) if employee is not None else ("1=1", ())
        local = datetime.fromtimestamp(self.clock(), timezone.utc).astimezone()
        day = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

        def rows(sql: str, extra: tuple) -> list[dict]:
            return [self._brief(row) for row in self.store.all(sql, (*params, *extra))]

        counts = {row["employee_key"]: {
            QUEUED: int(row["queued"]), RUNNING: int(row["running"]),
            "SUCCEEDED_TODAY": int(row["succeeded"]), FAILED: int(row["failed"]),
            NEEDS_REVIEW: int(row["needs_review"])} for row in self.store.all(
            f"SELECT employee_key, SUM(status='{QUEUED}') AS queued, "
            f"SUM(status='{RUNNING}') AS running, "
            f"SUM(status='{SUCCEEDED}' AND updated_at>=?) AS succeeded, "
            f"SUM(status='{FAILED}') AS failed, SUM(status='{NEEDS_REVIEW}') AS needs_review "
            f"FROM detail_task WHERE {scope} GROUP BY employee_key", (day, *params))}
        return {
            "queued": rows(f"SELECT * FROM detail_task WHERE {scope} AND status=? "
                           "ORDER BY queue_seq, id", (QUEUED,)),
            "running": self._with_run(rows(
                f"SELECT * FROM detail_task WHERE {scope} AND status=? ORDER BY id", (RUNNING,))),
            "recent": rows(f"SELECT * FROM detail_task WHERE {scope} AND last_result<>'' "
                           "ORDER BY updated_at DESC, id DESC LIMIT ?", (20,)),
            "counts": counts,
            "attention": self._with_run(rows(
                f"SELECT * FROM detail_task WHERE {scope} AND (status IN (?,?) OR "
                f"(status=? AND worker_reason_streak>=?)) "
                "ORDER BY updated_at DESC, id DESC LIMIT ?",
                (FAILED, NEEDS_REVIEW, QUEUED, 5, 500))),
        }

    # ---------- 内部 ----------

    def _with_run(self, items: list[dict]) -> list[dict]:
        """给明细行补上最近一批的步骤；两个页面共用同一份取法。"""
        for item in items:
            run = self.store.one(
                "SELECT step, step_started_at, steps_done, started_at, finished_at FROM detail_run "
                "WHERE detail_task_id=? ORDER BY id DESC LIMIT 1", (item["detail_id"],))
            item["step"] = run["step"] if run else ""
            item["step_started_at"] = run["step_started_at"] if run else None
            item["run_started_at"] = run["started_at"] if run else None
            item["finished_at"] = run["finished_at"] if run else None
            done = _load(run["steps_done"]) if run and run["steps_done"] else []
            item["steps_done"] = done if isinstance(done, list) else []
        return items

    def _detail(self, detail_id: int) -> dict:
        row = self.store.one("SELECT * FROM detail_task WHERE id=?", (int(detail_id),))
        if row is None:
            raise ValueError(f"明细不存在：{detail_id}")
        return row

    def _run(self, run_id: int) -> dict:
        row = self.store.one("SELECT * FROM detail_run WHERE id=?", (int(run_id),))
        if row is None:
            raise ValueError(f"批次不存在：{run_id}")
        return row

    def _tail(self) -> int:
        return int(self.store.one(
            "SELECT COALESCE(MAX(queue_seq),0)+1 AS n FROM detail_task")["n"])

    def _last_run_id(self, detail_id: int) -> int:
        return int(self.store.one("SELECT COALESCE(MAX(id),0) AS n FROM detail_run "
                                  "WHERE detail_task_id=?", (int(detail_id),))["n"])

    def _head(self, count: int) -> int:
        return int(self.store.one(
            "SELECT COALESCE(MIN(queue_seq),0) AS n FROM detail_task")["n"]) - count

    @staticmethod
    def _brief(row: dict) -> dict:
        worker = row["last_worker_reason"]
        attention = f"{row['label'] or row['business_key']} 需要人工处理：{worker}" if (
            row["status"] == QUEUED and int(row["worker_reason_streak"]) >= 5 and worker) else ""
        return {"detail_id": int(row["id"]), "employee": row["employee_key"],
                "business_key": row["business_key"], "sid": row["sid"], "status": row["status"],
                "reason": row["reason"], "outcome": row["outcome"],
                "last_worker_reason": worker, "attention": attention,
                "attempts": int(row["attempts"]), "window_waits": int(row["window_waits"]),
                "window_streak": int(row["window_streak"]),
                "worker_reason_streak": int(row["worker_reason_streak"]),
                "transient_rounds": int(row["transient_rounds"]),
                "auto_retries": int(row["auto_retries"]), "payload": _load(row["payload"]),
                "next_at": row["next_at"], "updated_at": row["updated_at"], "last_result": row["last_result"]}
