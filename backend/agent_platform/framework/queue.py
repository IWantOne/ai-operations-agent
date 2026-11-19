"""明细队列：detail_task / detail_run 的唯一状态写入口（spec §2）。

这里只写事实：谁在跑、跑了几轮、下一条什么时候能领。结果词表在 results.py；
窗口、员工、调度都不由本模块决定。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import time
from typing import Any, Callable, Literal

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
    reason TEXT NOT NULL DEFAULT '',
    window_waits INTEGER NOT NULL DEFAULT 0,
    transient_rounds INTEGER NOT NULL DEFAULT 0,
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
    reason TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    checkpoint TEXT NOT NULL DEFAULT '{}',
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

# 临时故障的重试节奏：第 1/2/3 轮各等一次，第 4 次不再等，直接记失败。
TRANSIENT_DELAYS = (60, 300, 900)

@dataclass(frozen=True)
class Claim:
    """一次领到的执行：明细 + 批次 + 员工跑这一条需要的东西。"""

    detail_id: int
    run_id: int
    sid: str
    business_key: str
    payload: dict
    employee: str


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _load(text: str) -> Any:
    return json.loads(text)


class DetailQueue:
    """明细队列。store 只需提供 execute/one/all/insert/update。"""

    def __init__(self, store: Any, clock: Callable[[], float] = time.time) -> None:
        self.store = store
        self.clock = clock

    # ---------- 通知 ----------

    def notify(self, employee: str, business_key: str, *, sid: str, payload: dict) -> int:
        now = self.clock()
        row = self.store.one(
            "SELECT * FROM detail_task WHERE employee_key=? AND business_key=?",
            (employee, business_key))
        if row is None:
            return int(self.store.insert("detail_task", {
                "employee_key": employee, "business_key": business_key, "sid": sid,
                "payload": _dump(payload), "status": QUEUED, "queue_seq": self._tail(),
                "created_at": now, "updated_at": now}))

        detail_id = int(row["id"])
        changed = _dump(payload) != row["payload"]
        if not changed and row["status"] in (QUEUED, RUNNING):
            return detail_id
        fields: dict[str, Any] = {"payload": _dump(payload), "sid": sid, "updated_at": now}
        if row["status"] == SUCCEEDED and changed:
            # 成功过的明细收到新数据：算新的一轮，计数清零，确认点不继承。
            fields.update(status=QUEUED, queue_seq=self._tail(), attempts=0, window_waits=0,
                          transient_rounds=0, dirty=0, next_at=None, shop_id="",
                          round_start_run_id=self._last_run_id(row["id"]))
        elif row["status"] == RUNNING:
            # 跑的时候数据变了：这次结果只算旧的，跑完再入一次队尾。
            fields["dirty"] = 1
        # 其余（QUEUED / FAILED / NEEDS_REVIEW）只更新数据，不自动重跑。
        self.store.update("detail_task", detail_id, **fields)
        return detail_id

    # ---------- 领取 ----------

    def claim(self, limit: int, shop_of: Callable[[str], str],
              employees: set[str] | None = None) -> list[Claim]:
        """从队首取：全局 RUNNING ≤ limit；同一 shop 最多 1 条；跳过 next_at 未到的。
           employees 给定时只领这些员工的明细，其余原样留在 QUEUED。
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
        for row in candidates:
            if len(claims) >= remaining:
                break
            try:
                shop_id = shop_of(row["sid"])
            except Exception as exc:
                # sid 解析失败只影响这一条：不建批次，按 WINDOW 回队尾，接着领后面的。
                self._back_to_queue(row, reason=str(exc), now=now,
                                    window_waits=int(row["window_waits"]) + 1,
                                    transient_rounds=int(row["transient_rounds"]), next_at=None)
                continue
            if shop_id in taken:
                continue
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
            # 进度跟着明细走：接着本轮最近一个有确认点的批次，不重头来。
            "checkpoint": previous["checkpoint"] if previous else "{}"}))

    # ---------- 结算 ----------

    def finish(self, run_id: int, result: Result) -> None:
        if not isinstance(result, (Succeeded, Failed, NeedsReview)):
            raise TypeError(
                f"结果只能是 Succeeded/Failed/NeedsReview，收到 {type(result).__name__}")
        run = self._run(run_id)
        detail = self._detail(run["detail_task_id"])
        now = self.clock()
        if isinstance(result, Succeeded):
            status, reason = SUCCEEDED, ""
        elif isinstance(result, Failed):
            status, reason = FAILED, result.reason
        else:
            status, reason = NEEDS_REVIEW, result.reason
        self.store.update("detail_run", run["id"], status=status, result=status, reason=reason,
                          evidence=result.evidence, finished_at=now)
        fields: dict[str, Any] = {"last_result": status, "reason": reason, "status": status,
                                  "shop_id": "", "next_at": None, "updated_at": now}
        if int(detail["dirty"]):
            fields.update(status=QUEUED, queue_seq=self._tail(), attempts=0, window_waits=0,
                          transient_rounds=0, dirty=0)
        self.store.update("detail_task", detail["id"], **fields)

    def requeue(self, run_id: int, *, kind: Literal["WINDOW", "TRANSIENT"], reason: str) -> None:
        run = self._run(run_id)
        detail = self._detail(run["detail_task_id"])
        now = self.clock()
        if kind == "WINDOW":
            self._back_to_queue(detail, reason=reason, now=now,
                                window_waits=int(detail["window_waits"]) + 1,
                                transient_rounds=int(detail["transient_rounds"]), next_at=None)
        elif kind == "TRANSIENT":
            rounds = int(detail["transient_rounds"]) + 1
            if rounds > len(TRANSIENT_DELAYS):
                # 不是新的回队尾：三轮用完就是一条明确的失败结果。
                self.finish(run["id"], Failed(
                    f"临时故障，已自动重试 {len(TRANSIENT_DELAYS)} 轮：{reason}"))
                return
            self._back_to_queue(detail, reason=reason, now=now,
                                window_waits=int(detail["window_waits"]),
                                transient_rounds=rounds,
                                next_at=now + TRANSIENT_DELAYS[rounds - 1])
        else:
            raise ValueError(f"回队尾种类只能是 WINDOW/TRANSIENT，收到 {kind}")
        # 批次不删：回队尾不是结果，确认点留给下一次接着跑。
        self.store.update("detail_run", run["id"], status=REQUEUED)

    def _back_to_queue(self, detail: dict, *, reason: str, now: float, window_waits: int,
                       transient_rounds: int, next_at: float | None) -> None:
        """回队尾：只改明细事实（含计数与原因），批次归调用方处理。"""
        self.store.update("detail_task", detail["id"], status=QUEUED, reason=reason,
                          window_waits=window_waits, transient_rounds=transient_rounds,
                          next_at=next_at, queue_seq=self._tail(), dirty=0, shop_id="",
                          updated_at=now)

    def rerun(self, detail_id: int) -> None:
        detail = self._detail(detail_id)
        if detail["status"] not in (FAILED, NEEDS_REVIEW):
            raise ValueError(f"只有 FAILED/NEEDS_REVIEW 可以重跑，当前 {detail['status']}")
        self._drop_submitted(detail)
        # 旧批次保留：谁重跑、什么时候重跑都还在档上。
        self.store.update("detail_task", detail["id"], status=QUEUED, queue_seq=self._tail(),
                          attempts=0, window_waits=0, transient_rounds=0, dirty=0,
                          next_at=None, shop_id="", updated_at=self.clock())

    def _drop_submitted(self, detail: dict) -> None:
        """人工已核对：下次继承的确认点去掉 _submitted，允许再次提交。"""
        inherited = self.store.one(
            "SELECT id, checkpoint FROM detail_run WHERE detail_task_id=? AND id>? "
            "AND checkpoint<>'{}' ORDER BY id DESC LIMIT 1",
            (detail["id"], int(detail["round_start_run_id"])))
        if inherited is None:
            return
        value = _load(inherited["checkpoint"])
        if value.pop("_submitted", None) is None:
            return
        self.store.update("detail_run", inherited["id"], checkpoint=_dump(value))

    # ---------- 确认点与恢复 ----------

    def checkpoint(self, run_id: int, value: dict) -> None:
        self.store.update("detail_run", self._run(run_id)["id"], checkpoint=_dump(value))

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
            "running": rows(f"SELECT * FROM detail_task WHERE {scope} AND status=? ORDER BY id",
                            (RUNNING,)),
            "recent": rows(f"SELECT * FROM detail_task WHERE {scope} AND last_result<>'' "
                           "ORDER BY updated_at DESC, id DESC LIMIT ?", (20,)),
            "counts": counts,
            "attention": rows(f"SELECT * FROM detail_task WHERE {scope} AND status IN (?,?) "
                              "ORDER BY updated_at DESC, id DESC LIMIT ?", (FAILED, NEEDS_REVIEW, 500)),
        }

    # ---------- 内部 ----------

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
        return {"detail_id": int(row["id"]), "employee": row["employee_key"],
                "business_key": row["business_key"], "sid": row["sid"],
                "status": row["status"], "reason": row["reason"],
                "attempts": int(row["attempts"]), "window_waits": int(row["window_waits"]),
                "transient_rounds": int(row["transient_rounds"]), "payload": _load(row["payload"]),
                "updated_at": row["updated_at"], "last_result": row["last_result"]}
