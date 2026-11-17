"""统一状态码：对外只有任务 5 个、窗口 4 个、业务 3 个。

内部仍保留细状态用于恢复和重试（例如 RUNNING、RETRY_WAIT、OPENING、SUBMISSION_UNKNOWN），
但接口和页面只暴露这里的值；细状态放进 raw_status / stage / reason，不再各自定义一套状态码。
"""

# 任务/请求/尝试
TASK = frozenset({"PENDING", "RUNNING", "SUCCEEDED", "FAILED", "NEEDS_REVIEW"})
# 窗口租约/资源
WINDOW = frozenset({"OPENING", "ACTIVE", "CLOSING", "CLOSED"})
# 业务台账
BUSINESS = frozenset({"PENDING", "DONE", "NEEDS_REVIEW"})

LABELS = {"PENDING": "待执行", "RUNNING": "执行中", "SUCCEEDED": "成功",
          "FAILED": "失败", "NEEDS_REVIEW": "需人工",
          "OPENING": "打开中", "ACTIVE": "使用中", "CLOSING": "回收中", "CLOSED": "已释放",
          "DONE": "已完成"}
TONES = {"PENDING": "queued", "RUNNING": "running", "SUCCEEDED": "done",
         "FAILED": "failed", "NEEDS_REVIEW": "failed",
         "OPENING": "running", "ACTIVE": "running", "CLOSING": "failed", "CLOSED": "idle",
         "DONE": "done"}

_TASK = {
    "STARTING": "PENDING", "QUEUED": "PENDING", "RETRY_WAIT": "PENDING",
    "RUNNING": "RUNNING", "PAUSED": "NEEDS_REVIEW",
    "SUCCEEDED": "SUCCEEDED", "FAILED": "FAILED", "CANCELLED": "FAILED",
    "TIMEOUT": "FAILED", "NEEDS_REVIEW": "NEEDS_REVIEW",
}
_WINDOW = {
    "OPENING": "OPENING", "ACTIVE": "ACTIVE", "OPEN": "ACTIVE",
    "CLOSING": "CLOSING", "RETURNED": "CLOSED", "FAILED": "CLOSED", "CLOSED": "CLOSED",
}


def task(value):
    """细执行状态 → 对外 5 个任务状态。"""
    return _TASK.get(str(value), "FAILED")


def window(value):
    """细租约/资源状态 → 对外 4 个窗口状态。"""
    return _WINDOW.get(str(value), "CLOSED")


def label(value):
    return LABELS.get(str(value), str(value))


def tone(value):
    return TONES.get(str(value), "queued")


def run_status():
    """明细里的“每次执行”统一用任务 5 态。"""
    return {"key": "status", "labels": dict(LABELS), "tones": dict(TONES)}


BUSINESS_LABELS = {"PENDING": "未完成", "DONE": "已完成", "NEEDS_REVIEW": "需人工"}
BUSINESS_TONES = {"PENDING": "queued", "DONE": "done", "NEEDS_REVIEW": "failed"}


def business_status():
    """业务台账对外只有 3 个状态；具体阶段放 stage。"""
    return {"key": "status", "labels": dict(BUSINESS_LABELS), "tones": dict(BUSINESS_TONES)}


def feedback(value):
    return {"NEW": "PENDING", "MANUAL": "NEEDS_REVIEW",
            "SUBMITTED": "DONE", "REMOVED": "DONE", "REJECTED": "DONE"}.get(str(value), "PENDING")


def claim(status, step):
    if step in {"BLOCKED", "SUBMISSION_UNKNOWN"}:
        return "NEEDS_REVIEW"
    if status in {"REIMBURSED", "DENIED", "CASE_CLOSED_NO_REPLY", "NO_ACTION_REQUIRED"}:
        return "DONE"
    return "PENDING"


def fba(state):
    if state in {"APPROVED", "REJECTED"}:
        return "DONE"
    if state in {"PREPARED_NOT_SUBMITTED", "READBACK_ONLY"}:
        return "PENDING"
    return "NEEDS_REVIEW"


def video(status):
    return {"PENDING": "PENDING", "READY": "PENDING", "DELIVERED": "DONE",
            "GONE": "DONE", "FAILED": "NEEDS_REVIEW",
            "BLOCKED": "NEEDS_REVIEW"}.get(str(status), "NEEDS_REVIEW")

