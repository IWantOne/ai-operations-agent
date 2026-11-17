"""视频脚本的页面桥：把 `page visit/exec` 请求转成浏览器调试端口上的 CDP 调用。

脚本不再启动 `ziniao-cli`，也不再自己开页；只接收框架传入的 `--debug-port`。
返回值保持旧 CLI 的信封形状，脚本里的解析逻辑不用改。
"""
import json
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
BACKEND = SCRIPTS.parents[3]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from agent_platform.connectors.cdp import CDP, CDPError, page_target  # noqa: E402


class Receipt:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


def _option(arguments, name, default=None):
    try:
        return arguments[arguments.index(name) + 1]
    except (ValueError, IndexError):
        return default


def _envelope(result=None, target_id="", error=""):
    if error:
        return {"ok": False, "error": {"message": error}}
    return {"ok": True, "data": {"ok": True, "data": {"targetId": target_id, "result": result}}}


def _target(port, target_id=None):
    return str(target_id or page_target(port))


def run(config, arguments):
    """执行 `page visit` 或 `page exec`，返回带 stdout 的信封。"""
    try:
        port = int(config["debugPort"])
    except (KeyError, TypeError, ValueError):
        return Receipt(stdout=json.dumps(_envelope(error="没有浏览器调试端口")),
                       stderr="没有浏览器调试端口", returncode=1)
    try:
        if len(arguments) < 2 or arguments[0] != "page":
            raise ValueError("只支持 page visit / page exec")
        action = arguments[1]
        target_id = _option(arguments, "--target-id") or ""
        if action == "visit":
            url = _option(arguments, "--url")
            if not url:
                raise ValueError("page visit 缺少 --url")
            target_id = _target(port, target_id)
            client = CDP(port, target_id, timeout=90)
            try:
                client.navigate(url)
                result = {"targetId": target_id, "url": client.url()}
            finally:
                client.close()
            return Receipt(stdout=json.dumps(_envelope(json.dumps(result), target_id)))
        if action == "exec":
            script = _option(arguments, "--script")
            if not script:
                raise ValueError("page exec 缺少 --script")
            timeout = float(_option(arguments, "--timeout", "30000")) / 1000
            target_id = _target(port, target_id)
            client = CDP(port, target_id, timeout=max(timeout, 1))
            try:
                evaluated = client.call("Runtime.evaluate", expression=script, returnByValue=True,
                                        awaitPromise=True, userGesture=True)
                if evaluated.get("exceptionDetails"):
                    detail = evaluated["exceptionDetails"].get("exception", {}).get("description")
                    raise CDPError(f"页面脚本出错：{detail or evaluated['exceptionDetails'].get('text')}")
                value = evaluated.get("result", {}).get("value")
            finally:
                client.close()
            result = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            return Receipt(stdout=json.dumps(_envelope(result, target_id)))
        raise ValueError(f"不支持的 page 子命令：{action}")
    except (CDPError, OSError, ValueError) as exc:
        return Receipt(stdout=json.dumps(_envelope(error=str(exc))), stderr=str(exc), returncode=1)


def resolve(debug_port, timeout=45):
    """返回当前活动页的 targetId/url/title，不再依赖 `page list`。"""
    port = int(debug_port)
    target_id = page_target(port, timeout=timeout)
    client = CDP(port, target_id, timeout=timeout)
    try:
        page = client.evaluate_json("(() => JSON.stringify({url: location.href, title: document.title}))()")
    finally:
        client.close()
    return {"targetId": target_id, "url": page.get("url", ""), "title": page.get("title", "")}
