"""索赔收件箱拉取：分页读取 ERP 待处理来源，登记本地台账并返回 Item。

只保存业务编号、货件、店铺/站点、数量和材料定位符；不保存来源正文。
已进入核验或已开案的记录，拉取只更新快照，不回退状态；排队由框架负责。
"""
import json
import time

from . import client, repository, rules
from ...framework.results import Item

MAX_PAGES = 50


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
        "material_files": _json(record.get("materialFiles") or []),
    }


def _int(value):
    return int(value) if isinstance(value, str) and value.lstrip("-").isdigit() else None


def _json(value):
    return json.dumps(value, ensure_ascii=False)


async def pull(ctx):
    """拉取一轮待索赔来源；每条返回一个 Item，交给框架去重入队。"""
    store = ctx.services.store
    erp = client.build(ctx)
    items = []
    added = updated = unchanged = 0
    cursor, pages = "0", 0
    while pages < MAX_PAGES:
        records, cursor, has_more = await client.pending(ctx, erp, cursor, 200)
        pages += 1
        now = time.time()
        with store.transaction():
            for record in records:
                values = _values(record)
                outcome = repository.upsert_source(store, values, now)
                case = repository.by_source(store, values["source_claim_id"])
                items.append(Item(business_key=str(values["source_claim_id"]),
                                  sid=str(case["sid"]),
                                  payload={"claim_id": str(case["id"])}))
                added += outcome == "added"
                updated += outcome == "updated"
                unchanged += outcome == "unchanged"
        if not has_more:
            break
    ctx.log("claim_synced", {"pages": pages, "added": added,
                             "updated": updated, "unchanged": unchanged})
    return items
