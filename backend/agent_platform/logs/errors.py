"""Exception evidence shared by boundaries; no state transitions or retry policy here."""
import json
import traceback
from copy import deepcopy

MAX_BODY_CHARS = 4000


def _body_text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return repr(value)


def _truncated_body(value):
    text = _body_text(value)
    if len(text) <= MAX_BODY_CHARS:
        return text, False
    return text[:MAX_BODY_CHARS] + f"…（截断，原 {len(text)} 字符）", True


class PersistedFailure(RuntimeError):
    """Transport saved evidence when the original exception object no longer exists.

    This carrier is never an additional diagnostic exception layer.
    """
    def __init__(self, evidence):
        self.evidence = deepcopy(evidence)
        super().__init__(evidence.get("error", "服务中断，未收到执行结果；需核对外部实际结果"))


def exception_details(exc):
    """Keep original types, messages, chained causes and stack locations."""
    if isinstance(exc, PersistedFailure):
        return deepcopy(exc.evidence)
    chain = []
    seen = set()
    current = exc
    saved_trace = ""
    saved_evidence = None
    body = None
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if body is None and getattr(current, "body", None) is not None:
            body = getattr(current, "body")
        if isinstance(current, PersistedFailure):
            saved_evidence = deepcopy(current.evidence)
            chain.extend(deepcopy(current.evidence.get("exception_chain", [])))
            saved_trace = current.evidence.get("traceback", "")
            break
        chain.append({"type": type(current).__name__, "message": str(current)})
        current = current.__cause__ or current.__context__
    details = {
        "error": " <- ".join(f"{item['type']}: {item['message']}" for item in chain),
        "exception_chain": chain,
        "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__, chain=saved_evidence is None)) + saved_trace,
    }
    if saved_evidence is not None:
        details["cause_evidence"] = saved_evidence
        if not saved_evidence.get("exception_chain"):
            details["error"] += " <- " + saved_evidence.get("error", "未收到执行结果")
    for field in ("returncode", "stdout", "stderr", "stderr_tail",
                  "output_call_id", "timeout_seconds"):
        value = getattr(exc, field, None)
        if value is not None:
            details[field] = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
    if body is not None:
        text, truncated = _truncated_body(body)
        details["body"] = text
        details["body_truncated"] = truncated
    return details
