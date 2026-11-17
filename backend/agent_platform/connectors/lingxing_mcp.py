"""领星远程 MCP 客户端：JSON-RPC tools/call，只做通信与结果归纳。

- 官方远程 MCP 暴露 help/search/action 三个工具，业务能力在 action 后面：
  ``tools/call`` → ``{name: "action", arguments: {toolId, params}}``。
- ``sellers()``：get_my_sids；``listings(sid, skus)``：erp_listing（精确 MSKU）。
- 返回统一的只读结构，供 FBA 补价校验；不写日志，不决定业务成功。
"""
import json
import urllib.error
import urllib.request

from .lingxing import LingxingError, MAX_BYTES

ACTION_TOOL = "action"
MARKETPLACE_CODE = "regular_price_currency_code"


class LingxingMcpClient:
    auth = "mcp"

    def __init__(self, url, key, timeout=30):
        if not url:
            raise ValueError("请先在「配置 → 工具 → 领星」填写 MCP 地址")
        if not key:
            raise ValueError("请先在「配置 → 工具 → 领星」填写 MCP Key")
        self.url = url
        self.key = key
        self.timeout = timeout
        self._id = 0

    def call(self, tool_id, params):
        self._id += 1
        body = json.dumps({
            "jsonrpc": "2.0", "id": self._id, "method": "tools/call",
            "params": {"name": ACTION_TOOL, "arguments": {"toolId": tool_id, "params": params}}},
            ensure_ascii=False).encode()
        request = urllib.request.Request(self.url, data=body, method="POST", headers={
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            "X-Mcp-Key": self.key})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise LingxingError("领星 MCP 返回超过 12MB，拒绝读取")
        except urllib.error.HTTPError as exc:
            raise LingxingError(f"领星 MCP 返回 HTTP {exc.code}", status=exc.code) from exc
        except urllib.error.URLError as exc:
            raise LingxingError(f"连接领星 MCP 失败：{exc.reason}") from exc
        envelope = _envelope(raw.decode("utf-8", "replace"))
        if not isinstance(envelope, dict):
            raise LingxingError(f"领星 MCP 返回无法解析：{raw.decode('utf-8', 'replace')[:300]}")
        if envelope.get("error"):
            raise LingxingError(f"领星 MCP 调用失败：{envelope['error']}",
                                body=envelope["error"])
        result = envelope.get("result") or {}
        content = result.get("content") if isinstance(result, dict) else None
        text = next((item.get("text") for item in content or []
                     if isinstance(item, dict) and item.get("type") == "text"), None)
        if not isinstance(text, str) or not text:
            raise LingxingError("领星 MCP 没有返回业务数据", body=result)
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise LingxingError("领星 MCP 业务数据无法解析", body=text[:500]) from exc
        if not isinstance(payload, dict):
            raise LingxingError("领星 MCP 业务数据不是对象", body=payload)
        if str(payload.get("code")) != "1" or payload.get("success") is False:
            raise LingxingError(
                f"领星 MCP 业务码 {payload.get('code')}：{payload.get('msg') or ''}".rstrip("："),
                code=payload.get("code"), body=payload)
        return payload

    def sellers(self):
        payload = self.call("get_my_sids", {})
        data = payload.get("data") or {}
        rows = data.get("list") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise LingxingError("领星 MCP 店铺目录返回不完整", body=payload)
        return {"code": 0, "data": [
            {"seller_id": row.get("seller_id"), "country_code": row.get("country_code"),
             "is_concept": row.get("is_concept"), "sid": row.get("id"),
             "name": row.get("name")}
            for row in rows if isinstance(row, dict)]}

    def listings(self, sid, skus):
        payload = self.call("erp_listing", {
            "sids": str(sid), "search_field": "msku", "exact_search": "1",
            "search_value": list(skus), "offset": 0, "length": 200, "pvi_ids": ""})
        data = payload.get("data") or {}
        inner = data.get("data") if isinstance(data, dict) else None
        rows = inner.get("list") if isinstance(inner, dict) else None
        if not isinstance(rows, list):
            raise LingxingError("领星 MCP Listing 返回不完整", body=payload)
        try:
            total = int(inner.get("total"))
        except (AttributeError, TypeError, ValueError) as exc:
            raise LingxingError("领星 MCP Listing 总数无效", body=payload) from exc
        return {"code": 0, "total": total, "data": [
            {"sid": row.get("store_id"), "seller_sku": row.get("msku"),
             "asin": row.get("asin"), "fnsku": row.get("fnsku"),
             "price": row.get("price"), "currency_code": _currency(row),
             "is_delete": row.get("is_delete"),
             "marketplace": row.get("marketplace_id") or row.get("marketplace")}
            for row in rows if isinstance(row, dict)]}


def _currency(row):
    for key in (MARKETPLACE_CODE, "currency_code", "currency_symbol",
                "listing_price_currency_code", "landed_price_currency_code"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _envelope(text):
    """兼容 JSON 与 SSE（data: 行）。"""
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            return json.loads(stripped)
        except ValueError:
            return None
    carrier = [line for line in text.splitlines() if line.startswith("data:")]
    if not carrier:
        return None
    try:
        return json.loads(carrier[-1][5:].strip())
    except ValueError:
        return None
