"""离线校验摄影需求员工：任务登记、拉取防重、回传状态机。不联网、不写正式库。

用法：python verification/erp_video_check.py
"""
import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.application import build_application
from agent_platform.database import Store
from agent_platform.employees import load_employee_tasks
from agent_platform.employees.erp_video import client, process as video_process, report
from agent_platform.workqueue import claim as claim_items, enqueue as enqueue_item, settle as settle_item

MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64


class Ctx:
    def __init__(self, inputs=None):
        self.input, self.logs = inputs or {}, []

    def log(self, action, content):
        self.logs.append((action, content))


def row(rid, site="美国", status="未开始", video_type="主图视频"):
    return {"id": rid, "asin": "b0test", "site": site, "country": "US",
            "videoType": video_type, "videoRatio": "16:9", "storeSid": "-3",
            "storeName": "测试店", "completionStatus": status}


def run(manager, handler, inputs=None):
    return asyncio.run(manager.jobs[handler].run(Ctx(inputs)))


class FakeErp:
    """只回答分页查询的假 ERP：第 1 页含重复编号，第 2 页状态已变。"""

    def __init__(self):
        self.requests = []

    def api(self, method, path, body=None):
        self.requests.append((method, path))
        page = int(path.split("pageNum=")[1].split("&")[0])
        pages = {1: [row("1"), row("1")], 2: [row("2", status="制作中")]}
        return {"status": 200, "body": {"code": 0, "data": {"total": 3, "list": pages.get(page, [])}}}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    store = Store(":memory:")
    manager, _ = build_application(store, None)
    load_employee_tasks(manager)

    tasks = store.all("SELECT name,handler,employee_key FROM task_info WHERE employee_key='erp_video'")
    assert {t["handler"] for t in tasks} == {"erp_video.pull", "erp_video.process"}, tasks
    spec = manager.details.get("erp_video.pull")
    assert spec and spec.kind == "cases", manager.details
    first_task = store.one("SELECT * FROM task_info WHERE handler='erp_video.pull'")
    view = spec.provider(manager, first_task)
    assert view["kind"] == "cases" and view["title"] and view["columns"] and "status" in view, view
    assert view.get("row_action", {}).get("name") == "generate_video", view.get("row_action")

    # 四类失败分类：重定向 FAILED；页面/证据类 WAITING；未知 BLOCKED。
    class Redirect(Exception):
        result = {"code": "ASIN_REDIRECT", "unrecoverable": True,
                  "requestedAsin": "B0G4GYDDC2", "landedAsin": "B0G4H14KP5",
                  "reason": "ASIN 重定向：请求 B0G4GYDDC2，落地 B0G4H14KP5"}

    class PageError(Exception):
        result = {"code": "PAGE_LOAD_FAILED", "reason": "页面打不开：timeout"}

    class EvidenceMissing(Exception):
        result = {"code": "EVIDENCE_MISSING", "reason": "商品页证据缺失：没有标题或正文"}

    class Unknown(Exception):
        result = {"code": "", "reason": "未知错误"}

    status, reason, evidence = video_process._failure(Redirect())
    assert status == "FAILED" and "B0G4GYDDC2" in reason and "B0G4H14KP5" in reason, reason
    assert evidence["requestedAsin"] == "B0G4GYDDC2", evidence
    status, reason, evidence = video_process._failure(PageError())
    assert status == "WAITING" and "页面打不开" in reason, reason
    status, reason, evidence = video_process._failure(EvidenceMissing())
    assert status == "WAITING" and "证据缺失" in reason, reason
    status, reason, evidence = video_process._failure(Unknown())
    assert status == "BLOCKED" and "未知错误" in reason, reason

    # 拉取：重复编号、状态已变的行只丢该条；重复拉取不新增记录。
    erp = FakeErp()
    client.build = lambda _manager: erp
    result = run(manager, "erp_video.pull")
    assert result == {"total": 1, "added": 1, "kept": 0, "reset": 0, "skipped": 0}, result
    assert len(erp.requests) == 2, erp.requests
    assert store.one("SELECT status,asin,site FROM erp_video_requirement")["status"] == "PENDING"
    assert run(manager, "erp_video.pull")["added"] == 0

    # 条目重试/next_at 归 workqueue：settle WAITING 后未到期不领，到期才领。
    item_id = enqueue_item(manager, "erp_video", "1", {"requirement_id": "1"})
    settle_item(manager, item_id, "WAITING", step="EVIDENCE", next_at=manager.clock() + 60,
                reason="等窗口")
    assert claim_items(manager, "erp_video") == []
    store.update("work_item", item_id, next_at=manager.clock() - 1)
    assert len(claim_items(manager, "erp_video")) == 1

    # 明细能把 video.process 的请求按 requirement_id 对回需求，而不是恒显示“待生成”。
    process_task = store.one("SELECT * FROM task_info WHERE handler='erp_video.process'")
    request_id = manager.submit(process_task["id"], input_data={"requirement_id": "1"})
    detail_view = manager.details["erp_video.process"].provider(manager, process_task)
    matched = next(row for row in detail_view["rows"] if row["requirement_id"] == "1")
    assert matched["runs"] and matched["runs"][0]["status"] == "PENDING", matched
    assert matched["runs"][0]["execution_id"] is None, matched
    store.update("work_request", request_id, status="CANCELLED")

    # 不支持的站点：不写 ERP，本地标待处理。
    store.insert("erp_video_requirement", {
        "requirement_id": "9", "asin": "B0X", "site": "EU", "country": "", "video_type": "主图视频",
        "video_ratio": "16:9", "store_sid": "", "store_name": "", "fingerprint": "", "status": "PENDING",
        "reason": "", "video_url": "", "storage_key": "", "evidence": "", "reopen_count": 0,
        "pulled_at": 0, "delivered_at": None, "updated_at": 0})
    result = run(manager, "erp_video.report")
    assert result == {"checked": 2, "delivered": 0, "blocked": 1, "failed": 0}, result
    assert store.one("SELECT status,reason FROM erp_video_requirement WHERE requirement_id='9'")["status"] == "BLOCKED"

    # 正常回传：上传回执先落 READY，回填成功后 DELIVERED。
    # 沙箱内 data 目录不能新建子目录，校验用临时目录代替运行时收件箱。
    report.INBOX = ROOT / ".tmp-probe" / "video-results"
    video = report.INBOX / "1.mp4"
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(MP4)
    seen = {}

    def upload(_client, path, timeout=None):
        seen["path"] = Path(path).name
        return "https://example.test/1.mp4", "key-1"

    def complete(_client, rid, url, key):
        seen["complete"] = (rid, url, key)
        return {"applied": True}

    client.upload, client.complete = upload, complete
    result = run(manager, "erp_video.report")
    assert result["delivered"] == 1, result
    saved = store.one("SELECT status,video_url,storage_key FROM erp_video_requirement WHERE requirement_id='1'")
    assert saved == {"status": "DELIVERED", "video_url": "https://example.test/1.mp4", "storage_key": "key-1"}, saved
    assert seen["path"] == "1.mp4" and seen["complete"][0] == "1"

    # ERP 把已交付需求放回未开始：立即重置成新单，不等重开间隔。
    row_delivered = store.one("SELECT delivered_at FROM erp_video_requirement WHERE requirement_id='1'")
    assert row_delivered["delivered_at"]
    client.pending = lambda _client, _max_pages: [row("1")]
    assert run(manager, "erp_video.pull")["reset"] == 1
    fresh = store.one("SELECT status,reason,video_url,storage_key FROM erp_video_requirement "
                      "WHERE requirement_id='1'")
    assert fresh == {"status": "PENDING", "reason": "", "video_url": "", "storage_key": ""}, fresh

    video.unlink(missing_ok=True)
    store.close()
    print("摄影需求员工校验通过：任务登记、拉取防重、回传与重开状态机")


if __name__ == "__main__":
    main()
