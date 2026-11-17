"""WebDriver 连接与凭据保护；CLI 不再是可选连接方式。"""
import asyncio
import http.client
import json
import os
import tempfile
import time
from uuid import uuid4

from .browser import Browser, ConnectorCode
from .errors import ConnectorError, Foreign
from ..logs.errors import exception_details
from ..logs.writer import LogWriter

# 店铺名后缀（…-UK / …-DE）→ 该店铺自己站点的域名后缀。
STORE_DOMAINS = {"UK": "co.uk", "US": "com", "DE": "de", "FR": "fr", "IT": "it", "ES": "es",
                 "CA": "ca", "JP": "co.jp", "MX": "com.mx", "AU": "com.au", "NL": "nl",
                 "SE": "se", "PL": "pl", "BE": "com.be", "TR": "com.tr", "AE": "ae",
                 "SA": "sa", "IE": "ie", "IN": "in", "SG": "sg", "BR": "com.br"}
from ..settings.secrets import protect
from ..settings.timing import TimingSettings
from ..settings.windows import WindowSettings


class WebDriverBrowser(Browser):
    """通过本机 WebDriver HTTP 接口操作店铺窗口。

    分层（见框架图）：

    - 传输层 request() 只调平台、只抛原始异常（ValueError 带 HTTP 码/正文），
      不写日志、不翻译为统一异常。
    - 公开方法（open / close / inspect / find_windows）调底层，catch 原始异常，
      用基类的 ConnectorCode 翻译成统一异常，写 resource_log，再抛统一异常。
    """

    label = "紫鸟 WebDriver"

    def __init__(self, store, stores, config):
        super().__init__(store, stores)
        self.config = config
        self.log = LogWriter(store, "resource_log")
        # 店铺 ID ↔ 窗口标识：getRunningInfo 常只给 browserOauth，不给 browserId。
        self.oauth = {}

    # ------------------------------------------------------------ 传输层
    # 只调平台、只抛原始异常，不写日志。
    def _discover_port(self):
        """配置端口连不上时，按本机紫鸟进程的监听端口重新找 WebDriver。"""
        from .discovery import client_ports, is_webdriver
        policy = TimingSettings(self.store).read()
        try:
            ports = client_ports(policy["discovery_scan_seconds"])
        except Exception:
            return None
        for port in ports:
            if port == self.config.get("port"):
                continue
            try:
                if is_webdriver(port, policy["discovery_probe_seconds"]):
                    return port
            except Exception:
                continue
        return None

    def request(self, action, **fields):
        payload = {"action": action, "requestId": str(uuid4()), **fields}
        if action != "getRunningInfo":
            payload.update({key: self.config[key] for key in ("company", "username", "password")})

        def safe(text):
            for key in ("password",):
                value = self.config.get(key)
                if value:
                    text = text.replace(value, "[REDACTED]")
                    text = text.replace(json.dumps(value)[1:-1], "[REDACTED]")
            return text

        def send(port):
            client = http.client.HTTPConnection(
                "127.0.0.1", port, timeout=TimingSettings(self.store).read()["webdriver_timeout_seconds"])
            try:
                client.request("POST", "/", json.dumps(payload).encode(), {"Content-Type": "application/json"})
                response = client.getresponse()
                return response.status, response.read().decode("utf-8", errors="replace")
            finally:
                client.close()

        try:
            status, raw = send(self.config["port"])
        except OSError:
            # 紫鸟客户端重启后本地 API 端口会变；先按进程端口重新发现一次。
            port = self._discover_port()
            if not port:
                raise
            self.config["port"] = port
            status, raw = send(port)
        display = safe(raw)
        if status != 200:
            raise ValueError(f"WebDriver {action}: HTTP {status}; 返回正文：{display}")
        result = json.loads(raw)
        if not isinstance(result, dict) or str(result.get("statusCode")) != "0":
            raise ValueError(f"WebDriver {action} 被对端拒绝；返回正文：{display}")
        if result.get("requestId") not in (None, payload["requestId"]):
            raise ValueError(f"WebDriver {action} requestId 不匹配；返回正文：{display}")
        return result, {"operation": action, "request_id": payload["requestId"],
                        "port": self.config["port"], "browser_id": fields.get("browserId"),
                        "http_status": status, "body": display}

    # ------------------------------------------------------------ 公开接口
    # 调底层 → 落原始证据 → 翻译成统一异常 → 写 resource_log → 抛统一异常。
    def _record(self, code, content, level="INFO"):
        self.log.write(code.value, content, level=level)

    @staticmethod
    def _safe_values(config, value):
        password = config.get("password")
        if isinstance(value, str) and password:
            return value.replace(password, "[REDACTED]")
        if isinstance(value, dict):
            return {key: WebDriverBrowser._safe_values(config, item) for key, item in value.items()}
        if isinstance(value, list):
            return [WebDriverBrowser._safe_values(config, item) for item in value]
        return value

    async def _observe(self, operation, **fields):
        """调底层的唯一入口：原始证据先落库，失败仍抛原始异常，翻译由调用方完成。"""
        try:
            result, raw = await asyncio.to_thread(self.request, operation, **fields)
        except Exception as exc:
            self._record(ConnectorCode.ERROR,
                         self._safe_values(self.config, {
                             "operation": operation, "request_id": None,
                             "port": self.config["port"], "browser_id": fields.get("browserId"),
                             **exception_details(exc)}), level="ERROR")
            raise
        self._record(ConnectorCode.RAW, raw)
        return result

    async def query(self, action, **fields):
        """只读查询：与公开方法共用同一条证据落库路径。"""
        return await self._observe(action, **fields)

    async def verify(self):
        await self.refresh_stores()
        if not self.stores:
            raise ConnectorError("紫鸟账户没有可用的店铺")
        return dict(self.stores)

    async def refresh_stores(self):
        """店铺池以紫鸟账户的店铺列表为准，不再由部署参数写死。"""
        try:
            result = await self._observe("getBrowserList")
        except Exception as exc:
            raise ConnectorError(f"读取店铺列表失败，远端结果不明：{exc}") from exc
        rows = result.get("browserList")
        if not isinstance(rows, list):
            raise ConnectorError("客户端未返回有效的店铺列表。")
        stores = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("isExpired"):
                continue
            shop_id = str(row.get("browserId") or "")
            if shop_id:
                stores[shop_id] = str(row.get("browserName") or shop_id)
                if row.get("browserOauth"):
                    self.oauth[shop_id] = str(row["browserOauth"])
        self.stores.clear()
        self.stores.update(stores)
        return stores

    async def _oauth_for(self, shop_id):
        if str(shop_id) not in self.oauth:
            await self.refresh_stores()
        return self.oauth.get(str(shop_id))

    async def _ensure_shop(self, shop_id):
        if shop_id in self.stores:
            return
        await self.refresh_stores()
        if shop_id not in self.stores:
            raise ConnectorError(f"店铺 {shop_id} 不在紫鸟账户的 {len(self.stores)} 个店铺里")

    async def inspect(self, window_ref):
        await self._oauth_for(window_ref)
        targets = {str(window_ref)}
        oauth = self.oauth.get(str(window_ref))
        if oauth:
            targets.add(oauth)
        try:
            result = await self._observe("getRunningInfo")
        except Exception as exc:
            raise ConnectorError(f"窗口 {window_ref} 检查请求失败，远端结果不明：{exc}") from exc
        rows = result.get("browsers")
        if not isinstance(rows, list):
            raise ConnectorError(f"getRunningInfo 缺少 browsers 数组：{result!r}")
        for row in rows:
            keys = (row.get("browserId"), row.get("browserOauth")) if isinstance(row, dict) else (row,)
            if not any(isinstance(k, (str, int)) and str(k) for k in keys):
                raise ConnectorError(f"getRunningInfo 窗口记录缺少标识：{row!r}")
            if any(str(k) in targets for k in keys if k not in (None, "")):
                return True
        return False

    async def open(self, shop_id):
        await self._ensure_shop(shop_id)
        try:
            running = await self.inspect(shop_id)
        except Exception as exc:
            raise ConnectorError(f"店铺 {shop_id} 开窗前检查失败，远端结果不明：{exc}") from exc
        if running is True:
            self._record(ConnectorCode.FOREIGN,
                         {"operation": "open", "store_id": shop_id,
                          "reason": "开窗前窗口已在运行，不接管也不关闭"}, level="WARNING")
            raise Foreign(f"店铺 {shop_id} 窗口已在运行，归属未经工作台确认，拒绝接管")
        try:
            # 默认有头：无头模式亚马逊可能判定为异常环境，把已登录店铺打回登录/切换账户页。
            # 操作者可以在「紫鸟连接」里显式开启无头；两种连接方式都读同一个开关。
            headless = WindowSettings(self.store).read()["headless"]
            result = await self._observe("startBrowser", browserId=shop_id, isHeadless=headless)
        except Exception as exc:
            raise ConnectorError(f"店铺 {shop_id} 开窗请求失败，远端结果不明：{exc}") from exc
        if not result.get("debuggingPort"):
            raise ConnectorError("紫鸟未返回调试端口。")
        if result.get("browserOauth"):
            self.oauth[str(shop_id)] = str(result["browserOauth"])
        wait = TimingSettings(self.store).read()["window_open_confirm_seconds"]
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                confirmed = await self.inspect(shop_id)
            except Exception as exc:
                raise ConnectorError(f"店铺 {shop_id} 开窗后检查失败，远端结果不明：{exc}") from exc
            if confirmed is True:
                self._record(ConnectorCode.OPENED, {"operation": "open", "store_id": shop_id})
                return shop_id
            await asyncio.sleep(1)
        try:
            await self._observe("stopBrowser", browserId=shop_id, duplicate=0)
        except Exception:
            pass
        raise ConnectorError(
            f"店铺 {shop_id} 开窗请求已返回（调试端口 {result.get('debuggingPort')}），"
            f"但 {wait} 秒内没在运行窗口列表里确认，已尝试关闭该窗口")

    async def close(self, window_ref):
        await self._oauth_for(window_ref)
        try:
            running = await self.inspect(window_ref)
        except Exception as exc:
            raise ConnectorError(f"窗口 {window_ref} 关闭前检查失败，远端结果不明：{exc}") from exc
        if running is False:
            self._record(ConnectorCode.CLOSED,
                         {"operation": "close", "store_id": window_ref, "reason": "关闭前已不在运行"})
            return
        try:
            await self._observe("stopBrowser", browserId=window_ref, duplicate=0)
        except Exception as exc:
            raise ConnectorError(f"窗口 {window_ref} 关闭请求失败，远端结果不明：{exc}") from exc
        wait = TimingSettings(self.store).read()["window_open_confirm_seconds"]
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                confirmed = await self.inspect(window_ref)
            except Exception as exc:
                raise ConnectorError(f"窗口 {window_ref} 关闭后检查失败，远端结果不明：{exc}") from exc
            if confirmed is False:
                self._record(ConnectorCode.CLOSED, {"operation": "close", "store_id": window_ref})
                return
            await asyncio.sleep(1)
        raise ConnectorError(f"窗口 {window_ref} 关闭请求已返回，但 {wait} 秒内未确认窗口已关闭")

    async def find_windows(self, shop_id):
        try:
            running = await self.inspect(shop_id)
        except Exception as exc:
            raise ConnectorError(f"店铺 {shop_id} 窗口查询失败，远端结果不明：{exc}") from exc
        return [shop_id] if running else []

    async def debug_port(self, shop_id):
        await self._oauth_for(shop_id)
        targets = {str(shop_id)}
        oauth = self.oauth.get(str(shop_id))
        if oauth:
            targets.add(oauth)
        try:
            result = await self._observe("getRunningInfo")
        except Exception as exc:
            raise ConnectorError(f"读取店铺 {shop_id} 调试端口失败，远端结果不明：{exc}") from exc
        rows = result.get("browsers")
        if not isinstance(rows, list):
            raise ConnectorError(f"getRunningInfo 缺少 browsers 数组：{result!r}")
        for row in rows:
            if not isinstance(row, dict):
                continue
            keys = (row.get("browserId"), row.get("browserOauth"))
            if any(str(key) in targets for key in keys if key not in (None, "")):
                port = row.get("debuggingPort")
                if not port:
                    raise ConnectorError(f"店铺 {shop_id} 的窗口在运行，但没有返回调试端口")
                return int(port)
        raise ConnectorError(f"店铺 {shop_id} 没有运行中的窗口，请先打开窗口再操作页面")

    async def launcher(self, shop_id):
        """店铺窗口的启动页：紫鸟给该店铺配置的首页，是唯一可靠的已登录入口。"""
        await self._oauth_for(shop_id)
        targets = {str(shop_id)}
        oauth = self.oauth.get(str(shop_id))
        if oauth:
            targets.add(oauth)
        try:
            result = await self._observe("getRunningInfo")
        except Exception as exc:
            raise ConnectorError(f"读取店铺 {shop_id} 启动页失败，远端结果不明：{exc}") from exc
        rows = result.get("browsers")
        if not isinstance(rows, list):
            raise ConnectorError(f"getRunningInfo 缺少 browsers 数组：{result!r}")
        for row in rows:
            if not isinstance(row, dict):
                continue
            keys = (row.get("browserId"), row.get("browserOauth"))
            if any(str(key) in targets for key in keys if key not in (None, "")):
                page = str(row.get("launcherPage") or "") or ""
                return self._default_home(shop_id) or page or None
        return self._default_home(shop_id)

    def _default_home(self, shop_id):
        """紫鸟没配启动页时，用店铺名后缀（…-UK）还原它自己的站点首页。

        账号在哪个站点是店铺属性；先落在店铺自己的站点，再用站点选择器切到目标站点，
        直接跳目标站点域名会被亚马逊要求重新认证。
        """
        name = str(self.stores.get(str(shop_id)) or "")
        suffix = name.rsplit("-", 1)[-1].strip().upper() if "-" in name else ""
        tld = STORE_DOMAINS.get(suffix)
        return f"https://sellercentral.amazon.{tld}/" if tld else None


class Connections:
    def __init__(self, store, stores, path):
        self.store, self.stores, self.path = store, stores, path
        saved = json.loads(protect(path.read_bytes(), True)) if path.exists() else None
        # 旧的 CLI 配置不再使用；没有 WebDriver 配置就保持未连接，等页面重新保存。
        self.config = saved if saved and saved.get("mode") == "webdriver" else None
        self.browser = self.adapter(self.config) if self.config else None
        self.lock = asyncio.Lock()

    def adapter(self, config):
        if not config:
            return None
        return WebDriverBrowser(self.store, self.stores, config)

    def summary(self):
        if not self.config:
            return None
        return {k: v for k, v in self.config.items() if k in ("mode", "company", "username", "port")}

    async def refresh(self):
        if self.browser is None:
            return dict(self.stores)
        return await self.sync_stores()

    def load_stores(self):
        """店铺池从数据库读；数据库由紫鸟账户列表同步。"""
        rows = self.store.all("SELECT shop_id, name, oauth FROM store_info WHERE expired=0 ORDER BY id")
        self.stores.clear()
        self.stores.update({row["shop_id"]: row["name"] for row in rows})
        if self.browser is None:
            return dict(self.stores)
        self.browser.stores = dict(self.stores)
        if isinstance(getattr(self.browser, "oauth", None), dict):
            self.browser.oauth.clear()
            self.browser.oauth.update({row["shop_id"]: row["oauth"] for row in rows if row["oauth"]})
        return dict(self.stores)

    async def sync_stores(self):
        """从紫鸟账户拉店铺列表并写库；失败时保留上次结果。"""
        if self.browser is None:
            raise ValueError("请先在「配置 → 工具 → 紫鸟连接」保存 WebDriver 连接")
        reply = await self.browser.query("getBrowserList")
        if isinstance(reply, tuple):
            reply = reply[0]
        rows = reply.get("browserList") if isinstance(reply, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("紫鸟返回的店铺列表格式无效。")
        now = time.time()
        with self.store.transaction():
            for row in rows:
                shop_id = str(row.get("browserId") or "")
                if not shop_id:
                    continue
                fields = {"shop_id": shop_id,
                          "name": str(row.get("browserName") or shop_id),
                          "platform": str(row.get("platform_name") or ""),
                          "account": str(row.get("store_username") or ""),
                          "expired": 1 if row.get("isExpired") else 0,
                          "oauth": str(row.get("browserOauth") or ""),
                          "seen_at": now}
                existing = self.store.one("SELECT id FROM store_info WHERE shop_id=?", (shop_id,))
                if existing:
                    self.store.update("store_info", existing["id"], **fields)
                else:
                    self.store.insert("store_info", fields)
        return self.load_stores()

    async def account_overview(self):
        if not self.config or self.browser is None:
            raise ValueError("请先在「配置 → 工具 → 紫鸟连接」保存 WebDriver 连接")
        account = self.summary()
        try:
            await self.sync_stores()
        except Exception as exc:
            raise ValueError("读取账户店铺失败：" + exception_details(exc)["error"]) from exc
        running_reply = await self.browser.query("getRunningInfo")
        if isinstance(running_reply, tuple):
            running_reply = running_reply[0]
        running_ids = set()
        window_error = ""
        windows = running_reply.get("browsers") if isinstance(running_reply, dict) else None
        if isinstance(windows, list):
            for row in windows:
                identifiers = [row.get("browserId"), row.get("browserOauth")] if isinstance(row, dict) else [row]
                identifiers = [str(value) for value in identifiers if isinstance(value, (str, int)) and str(value)]
                if not identifiers:
                    window_error = "部分窗口无法识别，窗口状态待核验。"
                running_ids.update(identifiers)
        else:
            window_error = f"窗口状态返回格式无效：{running_reply!r}"
        rows = []
        for row in self.store.all("SELECT * FROM store_info ORDER BY id"):
            identifiers = {row["shop_id"], row["oauth"]} - {""}
            opened = bool(identifiers & running_ids)
            rows.append({
                "provider": "ziniao",
                "id": row["shop_id"],
                "name": row["name"] or row["shop_id"],
                "platform": row["platform"] or "未提供",
                "account": row["account"] or "",
                "expired": bool(row["expired"]),
                "running": True if opened else None if window_error else False,
            })
        return {"account": {key: account.get(key) for key in ("company", "username", "mode")},
                "shops": rows, "window_error": window_error, "fetched_at": time.time()}

    async def configure(self, manager, values, save):
        async with self.lock:
            config = {"mode": "webdriver"}
            for key in ("company", "username", "password"):
                value = values.get(key)
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("请输入公司、账号和密码。")
                config[key] = value if key == "password" else value.strip()
            port = values.get("port")
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("请输入有效的本机端口（1–65535）。")
            config["port"] = port
            browser = WebDriverBrowser(self.store, self.stores, config)
            await browser.verify()
            self.stores.clear()
            self.stores.update(browser.stores)
            if save:
                leases = self.store.one("SELECT id FROM resource_lease WHERE status IN ('OPENING','ACTIVE','CLOSING') LIMIT 1")
                active = self.store.one("SELECT id FROM execution_info WHERE status IN ('STARTING','RUNNING','PAUSED') LIMIT 1")
                if leases or active:
                    raise ValueError("请等待当前执行结束、窗口归还后再切换连接。")
                sealed = protect(json.dumps(config).encode())
                with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as file:
                    tmp = file.name
                    file.write(sealed)
                try:
                    os.replace(tmp, self.path)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                self.config, self.browser = config, browser
                manager.pool.browser = browser
                await self.sync_stores()
            return {"connection": self.summary()}
