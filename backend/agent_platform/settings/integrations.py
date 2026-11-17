"""外部应用接入配置：飞书、领星等，支持 API 与 MCP 两种传输。

每个接入方独立保存（platform_setting 的 integration.<key>），App Secret 加密存放，
接口只返回是否已保存。超时属于运行时限，放在 settings/timing.py。
"""
import base64
import json

from ..logs.writer import LogWriter
from .secrets import protect

# 已知接入方的默认值；页面上的可编辑项都在这里定义。auth/transport 是逻辑，默认不给改。
PROVIDERS = {
    "feishu": {
        "label": "飞书",
        "transport": "api",
        "transports": ("api", "mcp"),
        "base_url": "https://open.feishu.cn",
        "auth": "token",
        "token_path": "/open-apis/auth/v3/tenant_access_token/internal",
        "token_field": "tenant_access_token",
        "mcp_command": "",
    },
    "lingxing": {
        "label": "领星",
        "transport": "api",
        "transports": ("api", "mcp"),
        "base_url": "https://openapi.lingxing.com",
        "auth": "lingxing",
        "token_path": "",
        "token_field": "access_token",
        "mcp_mode": "http",
        "mcp_url": "https://openmcp.lingxing.com/mcp-servers/lingxing-mcp",
        "mcp_command": "",
    },
    "effiseller": {
        "label": "智易飞",
        "transport": "api",
        "transports": ("api",),
        "base_url": "https://test.effiseller.com",
        "auth": "headers",
        "token_path": "",
        "token_field": "access_token",
        "mcp_command": "",
    },
}
FIELDS = ("transport", "base_url", "auth", "token_path", "token_field", "mcp_url", "mcp_command")
TRANSPORTS = ("api", "mcp")
AUTH_MODES = ("token", "headers", "none", "lingxing")


class IntegrationSettings:
    def __init__(self, store):
        self.store = store
        self.log = LogWriter(store, "system_log")

    def _key(self, provider):
        if provider not in PROVIDERS:
            raise ValueError(f"未知接入方：{provider}")
        return f"integration.{provider}"

    def _saved(self, provider):
        row = self.store.one("SELECT value FROM platform_setting WHERE key=?", (self._key(provider),))
        return json.loads(row["value"]) if row else {}

    def read(self, provider):
        """内部使用：返回含明文 App Secret 的配置。"""
        preset = PROVIDERS[provider]
        saved = self._saved(provider)
        settings = {**preset, **{field: saved[field] for field in FIELDS if field in saved}}
        settings["app_id"] = saved.get("app_id", "")
        settings["app_secret"] = (protect(base64.b64decode(saved["app_secret"]), True).decode()
                                  if saved.get("app_secret") else "")
        settings["mcp_key"] = (protect(base64.b64decode(saved["mcp_key"]), True).decode()
                               if saved.get("mcp_key") else "")
        settings.setdefault("mcp_mode", "stdio")
        settings["mcp_url"] = saved.get("mcp_url", preset.get("mcp_url", ""))
        return settings

    def public(self, provider):
        preset = PROVIDERS[provider]
        saved = self._saved(provider)
        return {"label": preset["label"],
                **{field: saved.get(field, preset.get(field, "")) for field in FIELDS},
                "transports": list(preset["transports"]),
                "mcp_mode": preset.get("mcp_mode", "stdio"),
                "mcp_url": saved.get("mcp_url", preset.get("mcp_url", "")),
                "app_id": saved.get("app_id", ""), "secret_set": bool(saved.get("app_secret")),
                "mcp_key_set": bool(saved.get("mcp_key"))}

    def all_public(self):
        return {provider: self.public(provider) for provider in PROVIDERS}

    def save(self, provider, values):
        preset = PROVIDERS[provider]
        current = self._saved(provider)
        merged = {field: values.get(field, current.get(field, preset.get(field, "")))
                  for field in FIELDS}
        merged["auth"] = preset["auth"]  # 认证方式是逻辑，随接入方固定
        app_id = values.get("app_id", current.get("app_id", ""))
        secret = values.get("app_secret", "")
        mcp_key = values.get("mcp_key", "")
        if merged["transport"] not in preset["transports"]:
            raise ValueError(f"{preset['label']} 只支持 {'、'.join(preset['transports'])} 传输")
        if merged["auth"] not in AUTH_MODES:
            raise ValueError("认证方式只能是 token、headers、lingxing 或 none")
        if not isinstance(merged["base_url"], str) or len(merged["base_url"]) > 512:
            raise ValueError("部署地址无效")
        if merged["base_url"] and not merged["base_url"].startswith(("http://", "https://")):
            raise ValueError("部署地址必须以 http(s):// 开头")
        if not isinstance(merged["mcp_url"], str) or len(merged["mcp_url"]) > 512:
            raise ValueError("MCP 地址无效")
        if merged["mcp_url"] and not merged["mcp_url"].startswith(("http://", "https://")):
            raise ValueError("MCP 地址必须以 http(s):// 开头")
        if not isinstance(app_id, str) or len(app_id) > 256:
            raise ValueError("App ID 无效")
        if not isinstance(secret, str) or len(secret) > 512:
            raise ValueError("App Secret 无效")
        if not isinstance(mcp_key, str) or len(mcp_key) > 512:
            raise ValueError("MCP Key 无效")
        if not isinstance(merged["mcp_command"], str) or len(merged["mcp_command"]) > 1024:
            raise ValueError("MCP 启动命令无效")
        if merged["transport"] == "api" and merged["auth"] == "token" and not merged["token_path"]:
            raise ValueError("token 认证需要填写获取 token 的路径")
        if merged["transport"] == "api" and merged["auth"] == "lingxing" \
                and not merged["base_url"]:
            raise ValueError("领星需要填写部署地址")
        if merged["transport"] == "mcp":
            if preset.get("mcp_mode", "stdio") == "http":
                if not merged["mcp_url"]:
                    raise ValueError("领星 MCP 需要填写 MCP 地址")
            elif not merged["mcp_command"]:
                raise ValueError("MCP 传输需要填写启动命令")
        saved = {**merged, "base_url": merged["base_url"].rstrip("/"),
                 "mcp_url": merged["mcp_url"].rstrip("/"), "app_id": app_id.strip(),
                 "app_secret": current.get("app_secret", ""),
                 "mcp_key": current.get("mcp_key", "")}
        if secret.strip():
            saved["app_secret"] = base64.b64encode(protect(secret.strip().encode())).decode()
        if mcp_key.strip():
            saved["mcp_key"] = base64.b64encode(protect(mcp_key.strip().encode())).decode()
        with self.store.transaction():
            self.store.execute("INSERT INTO platform_setting (key,value) VALUES (?,?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                               (self._key(provider), json.dumps(saved)))
            self.log.write("integration_settings_saved",
                           {"provider": provider, "transport": saved["transport"],
                            "base_url": saved["base_url"], "mcp_url": saved["mcp_url"],
                            "app_id": saved["app_id"],
                            "secret_set": bool(saved["app_secret"]),
                            "mcp_key_set": bool(saved["mcp_key"])})
        return self.public(provider)
