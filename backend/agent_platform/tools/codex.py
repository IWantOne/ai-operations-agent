"""Codex CLI 后端：供 llm.text（provider=codex）和 llm.image 复用。

- 命令、额外参数、单次上限来自「配置 → 工具」（platform_setting 的 tools.codex）。
- command 留空时使用 PATH 中的 codex；找不到就明确报错，不猜路径。
- 结果照实返回退出码、stdout、stderr；非零退出抛错并保留证据；超时先杀进程树。
- 额度/账号类失败在本模块识别并转成 ResourceUnavailable；普通 429 留给 is_transient。
- 日志由 ToolRegistry 写 tool_call_log（tool_start / tool_result / tool_error）。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import shlex
import shutil
import sys

from ..framework.deadline import rate_limit_retry_seconds, remaining_seconds
from ..framework.results import RateLimited, ResourceUnavailable, Transient

PREVIEW_LIMIT = 20000
TAIL_LIMIT = 4096
_RATE_LIMIT = re.compile(
    r"(exceeded retry limit[^\n]*\b429\b|\bstatus:\s*429\b|\bHTTP\s*429\b)", re.I)

# 额度/账号类报错的固定文本依据（2026-11-18，来自 Codex CLI 与 OpenAI 兼容接口的原始返回）。
# 只认这些完整短语，不按 “rate limit”“quota” 之类的单词猜，避免把普通限流误判成额度用完。
QUOTA_MARKERS = (
    "insufficient_quota",
    "insufficient quota",
    "exceeded your current quota",
    "exceeded your quota",
    "quota exceeded",
    "usage limit",
    "credit balance is too low",
    "insufficient balance",
    "余额不足",
    "额度用完",
    "额度不足",
    "额度已用尽",
    "额度已达上限",
    "rate limit 超过上限",
)


def resolve_codex(command):
    """返回可执行文件路径；留空时用 PATH 中的 codex。"""
    if command:
        candidate = shutil.which(command)
        if candidate:
            return candidate
        if Path(command).is_file():
            return str(Path(command))
        raise RuntimeError(f"Codex 可执行文件不存在：{command}")
    for name in ("codex", "codex.exe", "codex.cmd"):
        candidate = shutil.which(name)
        if candidate:
            return candidate
    raise RuntimeError("未找到 codex-cli；请在「配置 → 工具」填写可执行文件路径，或把 codex 加入 PATH")


def _preview(text):
    if len(text) <= PREVIEW_LIMIT:
        return text, False
    return text[:PREVIEW_LIMIT], True


def _tail(text):
    return text[-TAIL_LIMIT:] if len(text) > TAIL_LIMIT else text


def _last_line(text):
    for line in reversed((text or "").splitlines()):
        if line.strip():
            return line.strip()[:300]
    return ""


def failure_reason(returncode, stderr, stdout):
    """按类别给结论；原始 stderr 头/尾和退出码仍留在证据里。"""
    text = f"{stderr}\n{stdout}"
    line = _last_line(text)
    if _RATE_LIMIT.search(text):
        return "codex 429 限流：" + (line or "未给出原文")
    return f"codex 退出码 {returncode}：" + (line or "无 stderr")


def quota_marker(returncode, stderr, stdout):
    """命中额度/账号类报错时返回依据文本；否则返回空串。

    依据：报错原文里出现 QUOTA_MARKERS 中的完整短语，或 HTTP 402（Payment Required）。
    429 只有同时命中额度短语才算额度类；单独 429 是普通限流，交给 is_transient。
    """
    text = f"{stderr}\n{stdout}".lower()
    for marker in QUOTA_MARKERS:
        if marker in text:
            return marker
    return "HTTP 402" if int(returncode or 0) == 402 else ""


def resource_unavailable(resource, returncode, stderr, stdout):
    """额度/账号类失败 → ResourceUnavailable；普通失败返回 None。"""
    marker = quota_marker(returncode, stderr, stdout)
    if not marker:
        return None
    detail = " ".join(f"{stderr} {stdout}".split())[:300]
    return ResourceUnavailable(resource, f"额度/账号不可用（{marker}）：{detail}")


async def run_codex(settings, prompt, cwd=None, timeout=600):
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("codex 需要非空的 prompt")
    remaining = remaining_seconds(asyncio.get_running_loop().time())
    if remaining is not None and remaining < 60:
        raise Transient("明细剩余时间不足 60 秒，codex 不启动，回队尾再试")
    if remaining is not None:
        timeout = min(float(timeout), remaining)
    executable = resolve_codex(settings.get("codex_command", ""))
    extra = shlex.split(settings.get("codex_args", ""))
    argv = [executable, "exec", *extra, prompt]
    process = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError as exc:
        await _kill(process)
        failure = TimeoutError(f"codex 超时：{timeout:.0f} 秒")
        failure.timeout_seconds = timeout
        raise failure from exc
    raw_out = stdout.decode("utf-8", errors="replace")
    raw_err = stderr.decode("utf-8", errors="replace")
    out, out_cut = _preview(raw_out)
    err, err_cut = _preview(raw_err)
    err_tail = _tail(raw_err)
    result = {"returncode": process.returncode, "stdout": out, "stderr": err,
              "stdout_truncated": out_cut, "stderr_truncated": err_cut,
              "stderr_tail": err_tail}
    if process.returncode != 0:
        unavailable = resource_unavailable("codex", process.returncode, raw_err, raw_out)
        if unavailable is not None:
            raise unavailable
        # 非零退出不包装成成功；原始证据挂在异常上，ToolRegistry 会写 tool_call_log。
        if _RATE_LIMIT.search(f"{raw_err}\n{raw_out}"):
            failure = RateLimited(failure_reason(process.returncode, raw_err, raw_out),
                                  rate_limit_retry_seconds())
        else:
            failure = RuntimeError(failure_reason(process.returncode, raw_err, raw_out))
            failure.status = process.returncode
        failure.returncode = process.returncode
        failure.stdout = out
        failure.stderr = err
        failure.stderr_tail = err_tail
        raise failure
    return result


async def _kill(process):
    if process.returncode is not None:
        return
    if sys.platform == "win32":
        killer = await asyncio.create_subprocess_exec(
            "taskkill.exe", "/PID", str(process.pid), "/T", "/F",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await killer.wait()
    else:
        process.kill()
    await asyncio.wait_for(process.wait(), 5)
