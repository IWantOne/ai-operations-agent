"""摄影需求明细：只读查询，供任务详情面板按需读取。"""
import json
import re

from ...executions import status as execution_status
from . import repository

STATUS_LABELS = {"PENDING": "等待成片", "READY": "待回填", "DELIVERED": "已回传",
                 "FAILED": "已写失败原因", "BLOCKED": "待处理", "GONE": "ERP 已删除"}
STATUS_TONES = {"PENDING": "queued", "READY": "running", "DELIVERED": "done",
                "FAILED": "failed", "BLOCKED": "failed", "GONE": "failed"}
STAGE_LABELS = {"EVIDENCE": "读取商品", "STORYBOARD": "写分镜", "FRAMES": "出首帧",
                "SUBMITTED": "已提交", "CLIPS": "生成视频", "PACKAGED": "拼接成片",
                "REPORTED": "回传中", "DONE": "完成"}
LIMIT = 200


def _identity(values):
    return (str(values.get("asin") or ""), str(values.get("site") or ""),
            str(values.get("sid") or values.get("store_sid") or ""),
            str(values.get("video_type") or ""))


def _runs(manager):
    return repository.generate_runs(manager)


def _stage_progress(manager, execution_id, resume):
    stage = str(resume.get("stage") or "")
    work_id = (resume.get("task") or {}).get("task_id") or execution_id
    frames, clips = repository.shot_counts(manager, work_id)
    if stage == "FRAMES":
        return f"首帧 {frames}/9"
    if stage == "CLIPS":
        return f"分镜 {clips}/9"
    if stage == "SUBMITTED":
        return "提交中"
    if stage == "PACKAGED":
        return "拼接中"
    if stage == "REPORTED":
        return "回传中"
    return STAGE_LABELS.get(stage, "生成中")


def _progress(manager, row, runs):
    """返回进度、是否可再生成、当前执行，以及给详情行用的执行记录。"""
    identity = _identity(row)
    matched = [(run, task) for run, task in runs if _identity(task) == identity]
    active = next(((run, task) for run, task in matched
                   if run["status"] in {"QUEUED", "RETRY_WAIT", "RUNNING"}), None)
    chosen = active or (matched[0] if matched else None)
    if row["status"] == "DELIVERED" and not active:
        execution_id = chosen[0]["last_execution_id"] if chosen else None
        return "完成", False, execution_id, chosen[0] if chosen else None
    if ("待重做" in str(row["reason"] or "")) and not active:
        execution_id = chosen[0]["last_execution_id"] if chosen else None
        return "待重做", True, execution_id, chosen[0] if chosen else None
    if chosen is None:
        state = str(row.get("item_state") or "")
        if state == "WAITING":
            return "等待重试", False, None, None
        if state == "QUEUED":
            return "排队中", False, None, None
        if state == "BLOCKED":
            return "待人工处理", False, None, None
        return "待生成", bool(row["store_sid"]) and row["status"] == "PENDING", None, None
    run, _task = chosen
    execution_id = run["last_execution_id"]
    can_generate = bool(row["store_sid"]) and row["status"] == "PENDING" and active is None
    if not execution_id:
        return ("排队中" if active else "待执行"), can_generate, None, run
    execution = repository.execution(manager, execution_id)
    if execution is None:
        return "待执行", can_generate, execution_id, run
    try:
        resume = json.loads(execution["resume_data"] or "{}")
    except ValueError:
        resume = {}
    if active is not None:
        return _stage_progress(manager, execution_id, resume), False, execution_id, run
    if run["status"] == "CANCELLED":
        return "已停止", can_generate, execution_id, run, execution
    if execution["status"] in {"FAILED", "NEEDS_REVIEW"}:
        text = str(execution["error_message"] or "执行失败")
        low = text.lower()
        if "codex" in low:
            text = "codex有问题"
        else:
            text = re.sub(r"^[A-Za-z]+Error:\s*", "", text)
        return f"失败：{text[:80]}", can_generate, execution_id, run, execution
    if execution["status"] == "SUCCEEDED":
        return "待重做", can_generate, execution_id, run, execution
    return STAGE_LABELS.get(str(resume.get("stage") or ""), "待执行"), can_generate, execution_id, run, execution


def detail(manager, task):
    rows = repository.detail_rows(manager, LIMIT)
    runs = _runs(manager)
    for row in rows:
        result = _progress(manager, row, runs)
        progress, can_generate, execution_id, run = result[:4]
        execution = result[4] if len(result) > 4 else None
        row["stage"] = row["status"]
        row["stage_label"] = STATUS_LABELS.get(row["status"], row["status"])
        row["status"] = execution_status.video(row["status"])
        row["progress"] = progress
        row["can_generate"] = can_generate
        row["execution_id"] = execution_id
        row["runs"] = []
        if run is not None:
            status = str(run["status"])
            row["runs"] = [{
                "id": f"{row['requirement_id']}-{execution_id or run['id']}",
                "execution_id": execution_id,
                "status": execution_status.task(status),
                "raw_status": status,
                "reason": str(execution["error_message"] or "")[:120] if execution else "",
                "at": execution["started_at"] if execution else None,
            }]
    counts = repository.counts(manager)
    summary = " · ".join(f"{STATUS_LABELS.get(row['status'], row['status'])} {row['total']}"
                         for row in counts) or "暂无摄影需求"
    return {
        "kind": "cases",
        "completed": ["DONE"],
        "title": "摄影需求",
        "summary": summary,
        "row_action": {"name": "generate_video", "label": "生成视频",
                       "when": {"key": "can_generate", "in": [True]}},
        "columns": [
            {"key": "requirement_id", "label": "需求编号", "width": "130px"},
            {"key": "asin", "label": "ASIN", "width": "112px"},
            {"key": "site", "label": "站点", "width": "56px"},
            {"key": "video_type", "label": "类型", "width": "86px"},
            {"key": "status", "label": "状态", "width": "86px"},
            {"key": "stage_label", "label": "需求结果", "width": "110px"},
            {"key": "progress", "label": "进度", "width": "150px"},
            {"key": "reason", "label": "原因"},
            {"key": "updated_at", "label": "更新时间", "type": "time", "width": "100px"},
        ],
        "status": execution_status.business_status(),
        "run_status": execution_status.run_status(),
        "rows": rows,
    }
