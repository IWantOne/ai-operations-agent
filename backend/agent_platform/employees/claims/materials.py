"""索赔材料：按来源材料地址下载原件、校验类型与大小、保存哈希，并取出可用的申诉文案。"""
import asyncio
import hashlib
from pathlib import Path

from . import client, rules

ROOT = Path(__file__).resolve().parents[4]
EVIDENCE = ROOT / "data" / "claims"


def _copy_text(copies):
    """取唯一一份可直接提交的 default-items 文案；返回 (文案, 不可用原因)。"""
    default = [item for item in copies if item.get("templateId") == "default-items"]
    if not default:
        return "", "来源没有 default-items 申诉文案"
    usable = [item for item in default if not item.get("missingVariables")]
    if not usable:
        missing = sorted({name for item in default
                          for name in (item.get("missingVariables") or [])})
        return "", f"来源 default-items 文案缺少变量：{'、'.join(missing) or '未知'}"
    if len(usable) != 1:
        return "", "来源 default-items 文案不唯一，无法确定提交内容"
    text = str(usable[0].get("content") or "")
    if not text:
        return "", "来源 default-items 文案为空"
    if "{{" in text:
        return "", "来源 default-items 文案仍有占位符"
    if len(text) > 1000:
        return "", f"来源 default-items 文案 {len(text)} 字，超过亚马逊 1000 字上限"
    return text, ""


async def fetch(ctx, erp, claim, base_url, folder=None):
    """读取材料正文并下载全部附件；返回 (申诉文案, 附件列表, 问题原因)。"""
    if not claim["materials_url"]:
        return "", [], "来源没有提供材料地址"
    data = await client.materials(ctx, erp, claim["materials_url"], base_url)
    if str(data.get("sourceClaimId")) != str(claim["source_claim_id"]):
        return "", [], "材料与来源业务编号不一致"
    if str(data.get("shipmentId")) != claim["shipment_id"]:
        return "", [], "材料与来源货件不一致"
    files = data.get("attachments") or []
    if len(files) > rules.MAX_ATTACHMENTS:
        return "", [], f"来源附件 {len(files)} 份，超过 {rules.MAX_ATTACHMENTS} 份上限"
    text, problem = _copy_text(data.get("appealCopies") or [])
    if problem:
        return "", [], problem
    target = Path(folder) if folder else EVIDENCE / str(claim["source_claim_id"])
    timeout = ctx.services.timing.read()["erp_timeout_seconds"]
    saved = []
    for item in files:
        proof = rules.proof_type(item.get("type"))
        if not proof:
            # 装箱单等来源材料不在亚马逊文档上传的 proofType 里：留在来源，不下载不上传。
            continue
        name = str(item.get("fileName") or "")
        declared = str(item.get("fileSize") or "")
        url = str(item.get("downloadUrl") or "")
        if not name or "/" in name or "\\" in name or not url:
            return "", [], f"材料 {name or '未命名'} 缺少文件名或下载地址"
        if not declared.isdigit():
            return "", [], f"材料 {name} 缺少来源字节数"
        downloaded = await ctx.call(asyncio.to_thread, erp.download, url,
                                    timeout=timeout, readonly=True)
        content = downloaded["body"]
        problem = rules.attachment_problem(name, int(declared), content)
        if problem:
            return "", [], problem
        target.mkdir(parents=True, exist_ok=True)
        path = target / name
        path.write_bytes(content)
        saved.append({"name": name, "proof_type": proof,
                      "media_type": rules.media_type(name), "size": len(content),
                      "sha256": hashlib.sha256(content).hexdigest(), "path": str(path)})
    return text, saved, ""
