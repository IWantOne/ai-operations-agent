"""领星 OpenAPI 客户端：只做通信与签名，不做业务判断。

- ``token()``：POST /api/auth-server/oauth/access-token（multipart appId/appSecret）。
- ``request()``：按领星官方签名规则（MD5 + AES-ECB，key 为 App ID）发请求。
- ``sellers()`` / ``listings()``：只读店铺目录与 Listing 查询。
- 只抛原始异常 ``LingxingError``（带业务码、HTTP 状态和正文），不写日志。
"""
import base64
from contextlib import contextmanager
import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4

BASE_URL = "https://openapi.lingxing.com"
TOKEN_PATH = "/api/auth-server/oauth/access-token"
MAX_BYTES = 12 * 1024 * 1024


class LingxingLimiter:
    """领星全局并发上限 + 最小调用间隔；API 与 MCP 共用同一把闸。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._semaphore = threading.BoundedSemaphore(1)
        self._concurrency = 1
        self._interval = 0.0
        self._last = 0.0

    def configure(self, max_concurrency=1, min_interval=0.0):
        size = max(1, int(max_concurrency))
        interval = max(0.0, float(min_interval))
        with self._lock:
            if size != self._concurrency:
                self._semaphore = threading.BoundedSemaphore(size)
                self._concurrency = size
            self._interval = interval

    @contextmanager
    def slot(self):
        with self._lock:
            semaphore, interval = self._semaphore, self._interval
        semaphore.acquire()
        try:
            with self._lock:
                now = time.monotonic()
                wait = max(0.0, self._last + interval - now)
                self._last = now + wait
            if wait:
                time.sleep(wait)
            yield
        finally:
            semaphore.release()


LINGXING_LIMITER = LingxingLimiter()


class LingxingError(RuntimeError):
    """领星调用失败。保留业务码、HTTP 状态和返回正文。"""

    def __init__(self, message, *, code=None, status=None, body=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.body = body


class LingxingRateLimited(LingxingError):
    """领星限流（MCP/API 业务码 429、API 3001008、MCP 上游 HTTP 429）：等一段时间再来，不当场重试。

    只陈述被限流这一事实和原始证据，不决定等多久；等待时长由框架按
    runtime.timing 的 429 回队尾间隔给定，并转成 framework.results.RateLimited。
    """


def _decode(raw):
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except ValueError:
        return text


def _canonical_value(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def generate_sign(business, token, app_id, timestamp):
    """领星签名：参数按 key 排序拼成 canonical，MD5 后 AES-ECB 加密。"""
    try:
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise RuntimeError("缺少 cryptography：请先安装 backend/requirements.txt") from exc
    values = {**business, "access_token": token, "app_key": app_id, "timestamp": timestamp}
    canonical = "&".join(
        f"{key}={_canonical_value(values[key])}"
        for key in sorted(values)
        if values[key] not in ("", None))
    digest = hashlib.md5(canonical.encode()).hexdigest().upper()
    key = app_id.encode()
    if len(key) not in (16, 24, 32):
        raise ValueError("领星 App ID 长度必须为 16／24／32 字节，无法计算签名")
    padder = padding.PKCS7(128).padder()
    padded = padder.update(digest.encode()) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(encrypted).decode()


class LingxingClient:
    auth = "lingxing"

    def __init__(self, base_url, app_id, app_secret, timeout=30,
                 max_concurrency=1, min_interval=0.0):
        if not app_id or not app_secret:
            raise ValueError("请先在「配置 → 工具 → 领星」填写 App ID 和 App Secret")
        self.base_url = (base_url or BASE_URL).rstrip("/")
        self.app_id = app_id
        self.app_secret = app_secret
        self.timeout = timeout
        LINGXING_LIMITER.configure(max_concurrency, min_interval)
        self._token = None
        self._expires_at = 0.0

    def token(self):
        if self._token and time.monotonic() < self._expires_at - 60:
            return self._token
        boundary = uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"appId\"\r\n\r\n"
                f"{self.app_id}\r\n--{boundary}\r\nContent-Disposition: form-data; "
                f"name=\"appSecret\"\r\n\r\n{self.app_secret}\r\n--{boundary}--\r\n").encode()
        request = urllib.request.Request(
            self.base_url + TOKEN_PATH, data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        payload = self._send(request)
        data = payload.get("data") if isinstance(payload, dict) else None
        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:
            raise LingxingError("领星没有返回 access_token", body=payload)
        expires = data.get("expires_in") if isinstance(data, dict) else None
        self._token = token
        self._expires_at = time.monotonic() + (float(expires) if expires else 7200)
        return token

    def request(self, method="GET", path="/", query=None, body=None, headers=None):
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("path 必须以 / 开头")
        if method.upper() not in ("GET", "POST"):
            raise ValueError("领星只允许 GET 或 POST")
        token = self.token()
        timestamp = int(time.time())
        business = (body if method.upper() == "POST" else query) or {}
        sign = generate_sign(business, token, self.app_id, timestamp)
        params = {"access_token": token, "app_key": self.app_id, "timestamp": timestamp,
                  "sign": sign}
        if method.upper() == "GET":
            params.update(query or {})
        url = self.base_url + path + "?" + urllib.parse.urlencode(params)
        data = json.dumps(body, ensure_ascii=False).encode() if method.upper() == "POST" else None
        request = urllib.request.Request(
            url, data=data, method=method.upper(),
            headers={"Content-Type": "application/json", **(headers or {})})
        return self._send(request)

    def sellers(self):
        return self.request("GET", "/erp/sc/data/seller/lists")

    def listings(self, sid, skus):
        return self.request("POST", "/erp/sc/data/mws/listing", body={
            "sid": sid, "search_field": "seller_sku", "search_value": list(skus),
            "exact_search": 1, "is_delete": 0, "offset": 0, "length": 1000})

    def _send(self, request):
        with LINGXING_LIMITER.slot():
            return self._send_locked(request)

    def _send_locked(self, request):
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise LingxingError("领星返回超过 12MB，拒绝读取", status=response.status)
                payload = _decode(raw)
                if not isinstance(payload, dict):
                    raise LingxingError("领星返回不是 JSON 对象", body=payload)
                code = payload.get("code")
                if code is not None and str(code) not in ("0", "200"):
                    if str(code) == "3001008":
                        raise LingxingRateLimited("领星限流（3001008）", code=code, body=payload)
                    raise LingxingError(f"领星业务码 {code}", code=code, body=payload)
                return payload
        except urllib.error.HTTPError as exc:
            body = _decode(exc.read())
            if exc.code == 429:
                raise LingxingError("领星 HTTP 429 限流", status=exc.code, body=body) from exc
            if exc.code in (401, 403):
                raise LingxingError("领星认证被拒绝", status=exc.code, body=body) from exc
            raise LingxingError(f"领星返回 HTTP {exc.code}", status=exc.code, body=body) from exc
        except urllib.error.URLError as exc:
            raise LingxingError(f"连接领星失败：{exc.reason}") from exc
