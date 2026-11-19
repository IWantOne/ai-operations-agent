"""FBA 拉取：按紫鸟账号列出要核查的亚马逊店铺。

只读业务库，不借窗；每个账号一条明细，窗口与页面读取都在处理阶段。
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from ...framework.results import Item
from . import repository

SHANGHAI = ZoneInfo("Asia/Shanghai")


async def pull(ctx):
    day = datetime.now(SHANGHAI).date().isoformat()
    return [Item(business_key=f"audit:{row['account']}:{day}", sid=str(row["sid"]),
                 payload={"kind": "audit"})
            for row in repository.amazon_accounts(ctx.services.store)]
