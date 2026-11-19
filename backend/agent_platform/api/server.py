"""Serve the built Vue application and its local HTTP API."""
import asyncio
import json
import mimetypes
from pathlib import Path
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from ..logs import query_logs, read_logs
from ..logs.errors import exception_details

DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"
DETAIL_FIELDS = ("id", "employee_key", "business_key", "label", "sid", "shop_id", "payload",
                 "status", "queue_seq", "attempts", "last_result", "reason", "window_waits",
                 "transient_rounds", "next_at", "created_at", "updated_at")
RUN_FIELDS = ("id", "status", "result", "reason", "evidence", "checkpoint", "started_at",
              "finished_at", "interrupted_at")
STATUS = {"Succeeded": "SUCCEEDED", "Failed": "FAILED", "NeedsReview": "NEEDS_REVIEW"}


def result_payload(result) -> dict:
    """pull 结果转成页面认识的三态；其他类型直接暴露 KeyError。"""
    return {"status": STATUS[type(result).__name__], "reason": getattr(result, "reason", ""),
            "evidence": getattr(result, "evidence", "")}


def start_panel(app, port=8765, *, browser_label="紫鸟", shutdown_event=None,
                frontend_dir=DIST, connections=None):
    loop = asyncio.get_running_loop()
    token = secrets.token_urlsafe(24)
    frontend_dir = Path(frontend_dir).resolve()
    connections = connections or app.connections
    panel = {"browser_label": browser_label, "can_shutdown": shutdown_event is not None,
             "token": token}

    def employee_of(value) -> str:
        if value not in app.employees:
            raise ValueError(f"员工未加载：{value}")
        return value

    def detail_of(employee, detail_id: int) -> dict:
        row = app.store.one("SELECT * FROM detail_task WHERE id=?", (detail_id,))
        if row is None:
            raise ValueError("明细不存在")
        if employee and row["employee_key"] != employee:
            raise ValueError("明细不属于该员工")
        batches = app.store.all(
            "SELECT * FROM detail_run WHERE detail_task_id=? ORDER BY id", (detail_id,))
        return {"detail": {key: row[key] for key in DETAIL_FIELDS},
                "batches": [{key: run[key] for key in RUN_FIELDS} for run in batches]}

    async def action(name, values):
        if name == "pull":
            key = employee_of(values.get("employee"))
            return {"pull": result_payload(await app.scheduler.run_now(key))}
        if name == "rerun":
            app.queue.rerun(int(values["id"]))
            return {}
        if name == "auto":
            enabled = values.get("enabled")
            if type(enabled) is not bool:
                raise ValueError("auto 需要布尔值 enabled")
            app.scheduler.enabled = enabled
            app.logs["system"].write("auto_settings_saved", {"enabled": enabled})
            return {"auto": enabled}
        if name == "inspect_window":
            return await app.inspect_window(int(values["id"]))
        if name == "save_framework_settings":
            return {"framework": app.settings.save_framework(values)}
        if name == "save_window_settings":
            from ..settings.windows import WindowSettings
            return {"windows": WindowSettings(app.store).save(values)}
        if name == "save_tool_settings":
            return {"tools": app.tool_settings.save(values)}
        if name == "save_integration":
            provider = values.get("provider")
            return {"integration": app.integration_settings.save(provider, values)}
        if name == "test_integration":
            from ..tools.integrations import probe as integration_probe
            return {"integration": await integration_probe(app, values.get("provider"))}
        if name == "detect_webdriver":
            return await app.detect_webdriver()
        if name == "verify_connection":
            return await app.verify_connection(values)
        if name == "save_connection":
            return await app.save_connection(values)
        if name == "account_overview":
            return await app.account_overview()
        if name == "shutdown" and shutdown_event is not None:
            shutdown_event.set()
            return {}
        raise ValueError("操作不可用")

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, mime):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def json(self, status, data):
            self.reply(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def failure(self, status, exc):
            details = exception_details(exc)
            evidence = {"method": self.command, "path": urlsplit(self.path).path, **details}
            response = {"error": details["error"]}
            try:
                app.logs["system"].write("API_ERROR", evidence, level="ERROR")
            except Exception as log_error:
                # An unavailable log store must not erase the original HTTP failure.
                diagnostic = exception_details(log_error)
                response["log_error"] = diagnostic
                response["error"] += "; 错误日志保存失败：" + diagnostic["error"]
                print(json.dumps({**evidence, "log_error": diagnostic}, ensure_ascii=False),
                      file=sys.stderr, flush=True)
            self.json(status, response)

        def do_GET(self):
            url = urlsplit(self.path)
            try:
                if url.path == "/api/state":
                    return self.json(200, {**app.snapshot(), "panel": panel,
                                           "connection": connections.summary() if connections else None})
                if url.path == "/api/settings":
                    from ..settings.windows import WindowSettings
                    return self.json(200, {
                        "framework": app.settings.read_framework(),
                        "timing": app.settings.read(),
                        "tools": app.tool_settings.read(),
                        "integrations": app.integration_settings.all_public(),
                        "windows": WindowSettings(app.store).read(),
                    })
                if url.path == "/api/details":
                    query = parse_qs(url.query)
                    ids = query.get("id")
                    if not ids:
                        raise ValueError("需要 id")
                    employee = (query.get("employee") or [""])[-1]
                    return self.json(200, detail_of(employee, int(ids[-1])))
                if url.path == "/api/session":
                    return self.json(200, panel)
                if url.path == "/api/logs/query":
                    query = {key: values[-1] for key, values in parse_qs(url.query).items()}
                    options = {key: query[key] for key in ("source", "level", "category", "module", "event_type", "provider", "q", "call_id") if key in query}
                    for key in ("execution_id", "page", "page_size"):
                        if key in query:
                            options[key] = int(query[key])
                    for key in ("since", "until"):
                        if key in query:
                            options[key] = float(query[key])
                    return self.json(200, query_logs(app.store, **options))
                if url.path == "/api/logs":
                    ids = parse_qs(url.query).get("execution_id")
                    return self.json(200, read_logs(app.store, int(ids[-1]) if ids else None))
                if url.path == "/favicon.ico":
                    return self.reply(204, b"", "image/x-icon")
                resource = unquote(url.path[1:]) if url.path != "/" else "index.html"
                target = (frontend_dir / resource).resolve()
                if url.path.startswith("/api/") or not target.is_relative_to(frontend_dir):
                    return self.json(404, {"error": "文件不存在"})
                if not target.is_file():
                    if url.path == "/":
                        return self.json(503, {"error": "请先在 frontend 目录构建 Vue 前端（npm run build）"})
                    return self.json(404, {"error": "文件不存在"})
                self.reply(200, target.read_bytes(), mimetypes.guess_type(target)[0] or "application/octet-stream")
            except (ValueError, TypeError) as exc:
                self.failure(400, exc)
            except Exception as exc:
                self.failure(500, exc)

        def do_POST(self):
            try:
                path = urlsplit(self.path).path
                if path != "/api/action":
                    return self.json(404, {"error": "接口不存在"})
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 16384:
                    raise ValueError("请求正文长度无效")
                body = self.rfile.read(length).decode()
                if self.headers.get_content_type() == "application/json":
                    values = json.loads(body)
                else:
                    values = {k: v[-1] for k, v in parse_qs(body).items()}
                if not isinstance(values, dict):
                    raise ValueError("需要对象格式的请求")
                if not secrets.compare_digest(str(values.get("token", "")), token):
                    return self.json(403, {"error": "操作令牌无效"})
                timeout = app.settings.read()["api_action_timeout_seconds"]
                result = asyncio.run_coroutine_threadsafe(
                    action(values.get("action"), values), loop).result(timeout=timeout)
                self.json(200, {"ok": True, **(result or {})})
            except Exception as exc:
                self.failure(400, exc)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
