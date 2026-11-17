"""成片回传：把已就绪的 MP4 上传到 ERP，回填完成状态并回读核验。

成片来源：任务输入指定单条（requirement_id + video_path），或 data/video-results/<需求编号>.mp4。
上传成功先落 READY 回执再回填；回填前必读详情，ERP 已完成且成片不同时不覆盖。
"""
import asyncio
import time
from pathlib import Path

from . import client, repository, rules

ROOT = Path(__file__).resolve().parents[4]
INBOX = ROOT / "data" / "video-results"


def _file_for(requirement_id):
    return INBOX / f"{requirement_id}.mp4"


def register(manager):
    async def report(ctx):
        target = str(ctx.input.get("requirement_id") or "").strip()
        reason = str(ctx.input.get("reason") or "").strip()
        given_path = str(ctx.input.get("video_path") or "").strip()
        rows = repository.pending(manager)
        if target:
            rows = [row for row in rows if row["requirement_id"] == target]
            if not rows:
                raise ValueError(f"需求 {target} 不在待回传状态")
        if not rows:
            ctx.log("video_reported", {"checked": 0, "reason": "没有待回传的成片"})
            return {"checked": 0, "delivered": 0, "blocked": 0, "failed": 0}

        erp = client.build(manager)
        delivered = blocked = failed = 0
        errors = []
        for row in rows:
            rid = row["requirement_id"]
            try:
                if target and reason:
                    await asyncio.to_thread(client.fail, erp, rid, reason)
                    repository.update(manager, row["id"], status="FAILED", reason=reason, evidence="")
                    ctx.log("video_marked_failed", {"requirement_id": rid, "reason": reason})
                    failed += 1
                    continue
                if row["status"] == "READY" and row["video_url"] and row["storage_key"]:
                    await asyncio.to_thread(client.complete, erp, rid,
                                            row["video_url"], row["storage_key"])
                    repository.update(manager, row["id"], status="DELIVERED", reason="",
                                      delivered_at=time.time())
                    delivered += 1
                    continue
                problem = rules.delivery_problem(row)
                if problem:
                    repository.update(manager, row["id"], status="BLOCKED", reason=problem)
                    ctx.log("video_blocked", {"requirement_id": rid, "reason": problem})
                    blocked += 1
                    continue
                path = Path(given_path) if (target and given_path) else _file_for(rid)
                problem = rules.mp4_problem(path)
                if problem:
                    if path.exists() or (target and given_path):
                        repository.update(manager, row["id"], status="BLOCKED", reason=problem)
                        ctx.log("video_blocked", {"requirement_id": rid, "reason": problem})
                        blocked += 1
                    continue
                url, key = await asyncio.to_thread(
                    client.upload, erp, path,
                    manager.timing_settings.read()["erp_upload_timeout_seconds"])
                # 上传回执先落库：回填失败或进程中断后能直接重试回填，不重复上传。
                repository.update(manager, row["id"], status="READY", video_url=url,
                                  storage_key=key, reason="")
                await asyncio.to_thread(client.complete, erp, rid, url, key)
                repository.update(manager, row["id"], status="DELIVERED", reason="",
                                  delivered_at=time.time())
                ctx.log("video_delivered", {"requirement_id": rid, "url": url})
                delivered += 1
            except client.RequirementGone as exc:
                repository.update(manager, row["id"], status="GONE", reason=str(exc))
                ctx.log("video_delivery_failed", {"requirement_id": rid, "reason": str(exc)})
                failed += 1
                errors.append(f"{rid}：{exc}")
            except Exception as exc:
                repository.update(manager, row["id"], reason=str(exc)[:500])
                ctx.log("video_delivery_failed", {"requirement_id": rid, "reason": str(exc)[:300]})
                failed += 1
                errors.append(f"{rid}：{exc}")
        ctx.log("video_reported", {"checked": len(rows), "delivered": delivered,
                                    "blocked": blocked, "failed": failed})
        if errors and not delivered:
            raise RuntimeError("；".join(errors)[:1000])
        return {"checked": len(rows), "delivered": delivered, "blocked": blocked, "failed": failed}

    manager.register("erp_video.report", report)
