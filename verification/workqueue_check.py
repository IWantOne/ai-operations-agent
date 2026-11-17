"""离线校验业务条目队列：领取、执行请求关联、等待/完成/终止。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.database import Store
from agent_platform.workqueue import attach, claim, counts, enqueue, get, settle, settle_category
from agent_platform.workqueue.dispatch import claim_and_submit


class Ctx:
    id = 9
    attempt_id = 10
    task_id = 0


class Manager:
    def __init__(self):
        self.store = Store(":memory:")
        self.requests = []

    def clock(self):
        return 1000.0

    def submit_work(self, kind, inputs, **kwargs):
        self.requests.append((kind, inputs, kwargs))
        return 100 + len(self.requests)


def main():
    manager = Manager()
    item_id = enqueue(manager, "demo", "order-1", {"asin": "B0"})
    assert item_id == enqueue(manager, "demo", "order-1", {"asin": "B0"})
    rows = claim(manager, "demo")
    assert len(rows) == 1 and rows[0]["state"] == "QUEUED", rows
    attach(manager, item_id, 77)
    settle(manager, item_id, "WAITING", step="CHECK", attempts=1, next_at=2000.0,
           reason="等窗口")
    assert claim(manager, "demo") == []
    manager.clock = lambda: 2000.0
    rows = claim(manager, "demo")
    assert len(rows) == 1 and rows[0]["id"] == item_id, rows
    settle(manager, item_id, "DONE", step="DONE", attempts=1, reason="")
    assert claim(manager, "demo") == []
    assert get(manager, item_id)["execution_request_id"] == 77
    assert counts(manager) == [{"employee_key": "demo", "state": "DONE", "total": 1}]
    second = enqueue(manager, "demo", "order-2", {"asin": "B1"})
    pairs = claim_and_submit(manager, Ctx(), "demo", 1)
    assert len(pairs) == 1 and pairs[0][0] == second, pairs
    item_id, request_id = pairs[0]
    assert manager.requests[0][0] == "work_item.run", manager.requests
    assert get(manager, item_id)["execution_request_id"] == request_id
    infra = enqueue(manager, "demo", "order-3", {})
    settle_category(manager, infra, "infra", reason="等窗口")
    saved = get(manager, infra)
    assert saved["state"] == "WAITING" and saved["attempts"] == 0 and saved["next_at"] > 1000, saved
    business = enqueue(manager, "demo", "order-4", {})
    settle_category(manager, business, "business", reason="页面失败")
    saved = get(manager, business)
    assert saved["state"] == "WAITING" and saved["attempts"] == 1 and saved["next_at"] > 1000, saved
    unknown = enqueue(manager, "demo", "order-5", {})
    settle_category(manager, unknown, "unknown", reason="结果未知")
    assert get(manager, unknown)["state"] == "BLOCKED", get(manager, unknown)
    fatal = enqueue(manager, "demo", "order-6", {})
    settle_category(manager, fatal, "fatal", reason="重定向")
    assert get(manager, fatal)["state"] == "FAILED", get(manager, fatal)
    manager.store.close()
    print("业务条目队列校验通过：claim / attach / WAITING / DONE / submit / settle 四类")


if __name__ == "__main__":
    main()
