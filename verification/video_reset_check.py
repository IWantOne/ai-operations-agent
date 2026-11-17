"""Verify ERP reset clears the old local row, work item, assets and work dir."""
import asyncio
import tempfile
import time
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.database import Store
from agent_platform.employees.erp_video import client, pull, repository
from agent_platform.employees.video import artifacts, ledger, repository as video_repository
from agent_platform.workqueue import enqueue, find, settle

REQ = "1"
ASIN = "B0TEST"
SITE = "US"
SID = "-3"
TYPE = "SBV"


class Manager:
    def __init__(self, store):
        self.store = store
        self.jobs = {}

    def clock(self):
        return time.time()

    def register(self, name, handler, **_kwargs):
        self.jobs[name] = handler


class Ctx:
    def __init__(self):
        self.input = {"max_pages": 100}
        self.logs = []

    def log(self, action, content):
        self.logs.append((action, content))


def main():
    tmp = Path(tempfile.mkdtemp(prefix="video-reset-"))
    artifacts.BASE = tmp / "video"
    store = Store(":memory:")
    manager = Manager(store)
    old_task = artifacts.work_id(SID, ASIN, SITE, TYPE)
    old_dir = artifacts.BASE / str(old_task)
    old_dir.mkdir(parents=True)
    (old_dir / "facts.json").write_text("{}", encoding="utf-8")

    store.insert("erp_video_requirement", {
        "requirement_id": REQ, "asin": ASIN, "site": SITE, "country": "",
        "video_type": TYPE, "video_ratio": "16:9", "store_sid": SID, "store_name": "test",
        "fingerprint": "old", "status": "FAILED", "reason": "old failure", "video_url": "",
        "storage_key": "", "evidence": "old evidence", "pulled_at": 0, "delivered_at": None,
        "updated_at": 0, "attempts": 2, "next_at": None,
    })
    task = {"task_id": old_task, "requirement_id": REQ, "asin": ASIN, "site": SITE}
    video_repository.save_storyboard(store, task, {"scenes": [
        {"scene": 1, "start": "a", "action": "b", "camera": "c", "end": "d",
         "preserve": "p", "seconds": 5}]})
    frame = old_dir / "scene01.png"
    frame.write_bytes(b"x" * 100)
    video_repository.save_frame(store, task, 1, frame, "sha")
    ledger.ensure(store)
    ledger.settle(store, old_task, 1, ledger.FRAME, "DONE", "scene01.png", "sha")

    old_item = enqueue(manager, "erp_video", REQ, {"requirement_id": REQ})
    settle(manager, old_item, "BLOCKED", reason="old blocked")

    class FakeClient:
        @staticmethod
        def build(_manager):
            return object()

        @staticmethod
        def pending(_client, _max_pages):
            return [{"id": REQ, "asin": ASIN, "site": SITE, "country": "US",
                     "videoType": TYPE, "videoRatio": "16:9", "storeSid": SID,
                     "storeName": "test", "completionStatus": "\u672a\u5f00\u59cb"}]

        @staticmethod
        def fingerprint(_row):
            return "new"

    original = (client.build, client.pending, client.fingerprint)
    client.build, client.pending, client.fingerprint = (
        FakeClient.build, FakeClient.pending, FakeClient.fingerprint)
    try:
        pull.register(manager)
        result = asyncio.run(manager.jobs["erp_video.pull"](Ctx()))
    finally:
        client.build, client.pending, client.fingerprint = original

    assert result == {"total": 1, "added": 0, "kept": 0, "reset": 1, "skipped": 0}, result
    fresh = repository.by_requirement(manager, REQ)
    assert fresh["status"] == "PENDING" and fresh["reason"] == "" and fresh["evidence"] == "", fresh
    assert int(fresh["attempts"] or 0) == 0 and fresh["id"] != 0
    assert not old_dir.exists(), old_dir
    assert store.one("SELECT count(*) AS n FROM video_asset WHERE asin=? AND site=?", (ASIN, SITE))["n"] == 0
    assert store.one("SELECT count(*) AS n FROM video_storyboard WHERE task_id=?", (old_task,))["n"] == 0
    assert store.one("SELECT count(*) AS n FROM video_shot WHERE task_id=?", (old_task,))["n"] == 0
    item = find(manager, "erp_video", REQ)
    assert item is not None and item["state"] == "PENDING" and item["id"] != old_item, item
    store.close()
    print("video reset check passed")


if __name__ == "__main__":
    main()
