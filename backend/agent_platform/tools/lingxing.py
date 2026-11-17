"""领星接入：配置读取、连接测试与 FBA 补价用的客户端构造。

支持两种传输：
- ``api``：领星 OpenAPI（App ID／Secret 换 token 并签名）；
- ``mcp``：领星远程 MCP（``X-Mcp-Key``，tools/call → action）。
配置在「配置 → 工具 → 领星」；超时取 integration_timeout_seconds。
"""
import asyncio

from ..connectors.lingxing import LingxingClient


def build_client(manager):
    settings = manager.integration_settings.read("lingxing")
    timeout = manager.timing_settings.read()["integration_timeout_seconds"]
    if settings.get("transport") == "mcp":
        from ..connectors.lingxing_mcp import LingxingMcpClient
        return LingxingMcpClient(settings.get("mcp_url", ""), settings.get("mcp_key", ""), timeout)
    return LingxingClient(settings["base_url"], settings["app_id"], settings["app_secret"], timeout)


async def probe(manager):
    """配置页“测试连接”：读取店铺目录，返回可访问店铺数。"""
    def run():
        client = build_client(manager)
        body = client.sellers()
        rows = body.get("data") if isinstance(body, dict) else None
        return {"status": 200, "sellers": len(rows) if isinstance(rows, list) else None}

    return await asyncio.to_thread(run)
