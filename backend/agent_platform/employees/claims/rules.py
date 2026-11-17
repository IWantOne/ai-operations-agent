"""索赔业务规则：站点归一、来源校验、材料校验、状态文案。纯函数。"""
from pathlib import Path

SITES = {"美国": "US", "US": "US", "加拿大": "CA", "CA": "CA", "墨西哥": "MX", "MX": "MX",
         "英国": "GB", "UK": "GB", "GB": "GB", "德国": "DE", "DE": "DE", "日本": "JP", "JP": "JP"}
ORIGINS = {"US": "https://sellercentral.amazon.com", "CA": "https://sellercentral.amazon.ca",
           "GB": "https://sellercentral.amazon.co.uk", "DE": "https://sellercentral.amazon.de",
           "JP": "https://sellercentral.amazon.co.jp", "MX": "https://sellercentral.amazon.com.mx"}
MEDIA = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
MAGIC = {".pdf": b"%PDF", ".png": b"\x89PNG\r\n\x1a\n"}
MAX_ATTACHMENT = 5 * 1024 * 1024
MAX_ATTACHMENTS = 10

# 业务状态：与智易飞契约一致的七个，台账只记这一套。执行成败不属于业务状态。
STATUS_LABELS = {"NOT_SUBMITTED": "未提交", "SUBMITTED_PENDING": "已提交待回复",
                 "REIMBURSEMENT_INITIATED": "退款处理中", "REIMBURSED": "已退款",
                 "DENIED": "已拒绝", "CASE_CLOSED_NO_REPLY": "无回复关案",
                 "NO_ACTION_REQUIRED": "无需处理"}
STATUS_TONES = {"NOT_SUBMITTED": "queued", "SUBMITTED_PENDING": "running",
                "REIMBURSEMENT_INITIATED": "running", "REIMBURSED": "done",
                "DENIED": "failed", "CASE_CLOSED_NO_REPLY": "failed",
                "NO_ACTION_REQUIRED": "done"}
STATUSES = tuple(STATUS_LABELS)
# 处理阶段：只驱动取数、自动重试和人工操作，不是业务状态，明细里单独一列。
STEP_LABELS = {"INBOX": "待核验", "VERIFIED": "已核验待提交", "BLOCKED": "受阻",
               "SUBMISSION_UNKNOWN": "提交结果未知", "SUBMITTED": "已开案待回复",
               "CLOSED": "已收口"}
STEPS = tuple(STEP_LABELS)

# 这些原因靠重试不会变好：映射缺失/歧义、亚马逊判定不可索赔。
# 文案问题不在这里：智易飞补正文后要能自动恢复，由 claim_text_retry_seconds 控制慢重试。
PERMANENT_BLOCKS = ("没有绑定紫鸟账号", "前缀匹配到多个紫鸟店铺", "对应多个紫鸟账号",
                    "亚马逊没有返回差异", "不符合调查资格")


def text_blocked(reason):
    """正文缺失/超长/占位符这类问题，等智易飞修数据后再慢重试。"""
    text = str(reason or "")
    return "文案" in text or "default-items" in text
# 同一条索赔自动重试的批次上限；人工「重新排队」不受此限制。



def retryable(reason):
    text = str(reason or "")
    if not text:
        return False
    return not any(token in text for token in PERMANENT_BLOCKS)


def site_of(country):
    return SITES.get(str(country or "").strip().upper(), "")


def origin_of(site):
    return ORIGINS.get(site, "")


def media_type(name):
    return MEDIA.get(Path(name).suffix.lower(), "")


def attachment_problem(name, size, content):
    """材料校验：扩展名、大小、魔数；返回原因，合格返回空串。"""
    if media_type(name) == "":
        return f"材料 {name} 不是 PDF/PNG/JPEG"
    if not isinstance(size, int) or size <= 0 or size > MAX_ATTACHMENT:
        return f"材料 {name} 大小无效（{size} 字节，单份上限 5 MB）"
    if len(content) != size:
        return f"材料 {name} 实际字节数与来源声明不一致"
    suffix = Path(name).suffix.lower()
    magic = MAGIC.get(suffix)
    if magic and not content.startswith(magic):
        return f"材料 {name} 文件头与扩展名不符"
    if suffix in {".jpg", ".jpeg"} and not content.startswith(b"\xff\xd8\xff"):
        return f"材料 {name} 文件头与扩展名不符"
    return ""


# 来源证明类型 → 亚马逊文档上传的 proofType。装箱单不在可上传类型里，只留在来源。
PROOF_TYPES = {"PROFORMA_INVOICE": "INVOICE", "INVOICE": "INVOICE", "POD": "POD"}


def proof_type(source_type):
    return PROOF_TYPES.get(str(source_type or "").upper(), "")



def quantities(record):
    """来源数量 → 整数；缺失保持 None，不补 0。"""
    result = {}
    for key in ("shippedQuantity", "receivedQuantity", "shortageQuantity"):
        value = record.get(key)
        result[key] = int(value) if isinstance(value, str) and value.lstrip("-").isdigit() else None
    return result


def quantity_problem(record):
    values = quantities(record)
    shortage = values["shortageQuantity"]
    if shortage is None or shortage <= 0:
        return "来源短缺数量缺失或不大于 0，不能作为索赔依据"
    if values["shippedQuantity"] is not None and values["receivedQuantity"] is not None:
        if values["shippedQuantity"] - values["receivedQuantity"] != shortage:
            return (f"来源数量不一致：发货 {values['shippedQuantity']}、实收 "
                    f"{values['receivedQuantity']}、短缺 {shortage}")
    return ""


def operator(record, fallback="索赔数字员工"):
    name = str(record.get("operator_name") or "").strip()
    return name[:100] if name else fallback
