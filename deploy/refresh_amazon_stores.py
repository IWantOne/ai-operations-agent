"""生成紫鸟侧店铺目录：亚马逊店铺（负数 sid）→ 账号 → 站点。

用法：python deploy/refresh_amazon_stores.py
读取智易飞的店铺授权目录，写到 deploy/amazon-stores.json；不改任何业务数据。
"""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.connectors.effiseller import EffisellerClient
from agent_platform.settings.integrations import IntegrationSettings

FIELDS = ("id", "sid", "sellerName", "accountId", "amazonSellerId",
          "marketplaceId", "marketplace", "currencyCode", "region", "platform")


def live_settings():
    database = ROOT / "database" / "sqlite" / "unified.sqlite3"
    connection = sqlite3.connect(database)
    try:
        row = connection.execute(
            "SELECT value FROM platform_setting WHERE key='integration.effiseller'").fetchone()
    finally:
        connection.close()
    if not row:
        raise RuntimeError("数据库里没有智易飞接入配置")
    value = row[0]

    class Shim:
        def one(self, sql, params=()):
            return {"value": value}

    return IntegrationSettings(Shim()).read("effiseller")


def main():
    settings = live_settings()
    erp = EffisellerClient(settings["base_url"], settings["app_id"], settings["app_secret"], 30)
    body = erp.api("GET", "/api/open/amazon/erp-ads/store/auth/enabled-stores").get("body")
    rows = body.get("data") if isinstance(body, dict) else None
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("智易飞店铺授权目录为空或结构异常")
    stores = [{key: row.get(key) for key in FIELDS if row.get(key) is not None} for row in rows]
    target = ROOT / "deploy" / "amazon-stores.json"
    target.write_text(json.dumps(stores, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写入 {target}，{len(stores)} 家店铺")


if __name__ == "__main__":
    main()
