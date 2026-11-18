"""索赔收件箱同步：分页读取 ERP 待处理来源，登记本地台账。

只保存业务编号、货件、店铺/站点、数量和材料定位符；不保存来源正文。
已进入核验或已开案的记录，同步只更新快照，不回退状态。
"""
import asyncio
import json
import time

from . import client, repository, rules
from ...workqueue import notify


def register(manager):
    async def sync(ctx):
        max_pages = int(ctx.input.get("max_pages", 50))
        erp = client.build(manager)
        now = time.time()
        added = updated = unchanged = 0
        cursor, pages = "0", 0
        with manager.store.transaction():
            while pages < max_pages:
                records, cursor, has_more = await asyncio.to_thread(
                    client.pending, erp, cursor, 200)
                pages += 1
                for record in records:
                    outcome = repository.upsert_source(manager, _values(record), now)
                    case = repository.by_source(manager, record["sourceClaimId"])
                    if case is not None:
                        notify(manager, "claims", str(case["id"]),
                               label=f"索赔 {case['source_claim_id']}", sid=case["sid"],
                               payload={"claim_id": str(case["id"])})
                    added += outcome == "added"
                    updated += outcome == "updated"
                    unchanged += outcome == "unchanged"
                if not has_more:
                    break
        ctx.log("claim_synced", {"pages": pages, "added": added,
                                  "updated": updated, "unchanged": unchanged})
        return {"pages": pages, "added": added, "updated": updated, "unchanged": unchanged}

    manager.register("claims.pull", sync, restart_safe=True)


def _values(record):
    return {
        "source_claim_id": record["sourceClaimId"],
        "shipment_id": record["shipmentId"],
        "shipment_db_id": str(record.get("shipmentDbId") or ""),
        "sid": record.get("sid", ""),
        "amazon_sid": record.get("amazonSid", ""),
        "country": record.get("country", ""),
        "site": rules.site_of(record.get("country")),
        "store_name": record.get("storeName", ""),
        "quantity_source": record.get("quantitySource", ""),
        "shipped_quantity": _int(record.get("shippedQuantity")),
        "received_quantity": _int(record.get("receivedQuantity")),
        "shortage_quantity": _int(record.get("shortageQuantity")),
        "materials_url": record.get("materialsUrl", ""),
        "material_files": json.dumps(record.get("materialFiles") or [], ensure_ascii=False),
    }


def _int(value):
    return int(value) if isinstance(value, str) and value.lstrip("-").isdigit() else None
