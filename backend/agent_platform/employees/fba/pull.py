"""FBA 拉取：每个紫鸟账号的每个站点一条稳定明细，按“今天是否已核过”决定重开。

只读业务库，不借窗；账号下的全部正数 sid 经 ``sid_link`` 接到智易飞目录的
``marketplace_id``，按 ``(账号, marketplace_id)`` 去重。查不到站点的 sid 不生成
明细，记一条 ``fba_candidate_excluded`` 原因后可查；不回退账号平台、不猜站点。

``business_key`` 固定为 ``audit:{账号}:{站点}``，不带日期：同一账号站点永远只有一行明细。
是否重开由 ``fba_cost_audit_day``（最近核价日期与结果）判断——今天核过的不生成；
上次没成功的等人工重跑（框架语义：失败/需人工是终态，不自动重跑）。
"""
from ...framework.results import Item
from . import repository


def payload_for(account, marketplace, day):
    """明细 payload：目标站点、账号（回写核价日期用）和本次核价日期（跨天重开用）。"""
    return {"kind": "audit", "account": str(account), "marketplace": str(marketplace),
            "audit_day": str(day)}


def _skip(done, day):
    """这条账号站点本轮是否不该生成明细。

    今天已核过（无论成功失败）；或上次结果不是成功（FAILED/NEEDS_REVIEW 是终态，
    等人工重跑）。两者都不重新生成 Item，避免每天发一条框架不会执行的空通知。
    """
    if done is None:
        return False
    return str(done["audited_on"]) == day or str(done["result"]) != "SUCCEEDED"


async def pull(ctx):
    day = repository.today()
    audited = repository.audit_days(ctx.services.store)
    details = {}
    for row in repository.amazon_bindings(ctx.services.store):
        account, sid = str(row["account"]), int(row["sid"])
        marketplace = str(row["marketplace"] or "").strip()
        if not marketplace:
            ctx.log("fba_candidate_excluded", {
                "scope": "pull", "account": account, "sid": str(sid),
                "reason": "缺少 marketplace_id，不生成明细"})
            continue
        key = (account, marketplace)
        if key not in details or sid < int(details[key]["sid"]):
            details[key] = {"account": account, "sid": sid, "marketplace": marketplace}
    items, skipped = [], 0
    for (account, marketplace), row in sorted(details.items()):
        if _skip(audited.get((account, marketplace)), day):
            skipped += 1
            continue
        items.append(Item(business_key=f"audit:{account}:{marketplace}", sid=str(row["sid"]),
                          payload=payload_for(account, marketplace, day)))
    if skipped:
        ctx.log("fba_pull_skipped", {"day": day, "skipped": skipped, "total": len(details)})
    return items
