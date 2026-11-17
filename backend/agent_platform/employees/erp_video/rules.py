"""摄影需求的字段归一与交付前校验；纯函数，不碰接口和数据库。"""

SITES = {"美国": "US", "加拿大": "CA", "墨西哥": "MX", "英国": "UK", "GB": "UK",
         "德国": "DE", "意大利": "IT", "法国": "FR", "西班牙": "ES"}
SUPPORTED_SITES = {"US", "CA", "MX", "UK", "DE", "IT", "FR", "ES"}
VIDEO_TYPES = {"主图视频": "商品展示", "SBV": "广告视频"}
STATUSES = {"未开始": "PENDING", "制作中": "IN_PROGRESS", "已完成": "DELIVERED", "失败": "FAILED"}
MAX_VIDEO_BYTES = 256 * 1024 * 1024


def normalize(row):
    """ERP 一行 → 本地快照字段；只做归一，不在这里拒绝整批。"""
    site = str(row.get("site") or "").strip().upper()
    site = SITES.get(site, site)
    return {
        "requirement_id": str(row.get("id") or "").strip(),
        "asin": str(row.get("asin") or "").strip().upper(),
        "site": site,
        "country": str(row.get("country") or "").strip(),
        "video_type": str(row.get("videoType") or "").strip(),
        "video_ratio": str(row.get("videoRatio") or "").strip(),
        "store_sid": str(row.get("storeSid") or "").strip(),
        "store_name": str(row.get("storeName") or "").strip(),
        "status": STATUSES.get(str(row.get("completionStatus") or "").strip(), "UNKNOWN"),
    }


def delivery_problem(values):
    """交付前能明确说出的问题；返回原因，没问题返回空串。"""
    if values.get("site") not in SUPPORTED_SITES:
        return (f"站点 {values.get('site') or '空'} 不是支持的单国站点"
                "（美国/US、加拿大/CA、墨西哥/MX、英国/UK、德国/DE、意大利/IT、法国/FR、西班牙/ES）")
    if values.get("video_type") not in VIDEO_TYPES:
        return f"视频类型 {values.get('video_type') or '空'} 尚未适配（当前支持主图视频、SBV）"
    if not values.get("asin"):
        return "需求没有 ASIN，无法确认商品身份"
    return ""


def purpose(values):
    return VIDEO_TYPES.get(values.get("video_type"), "")


def mp4_problem(path):
    """成片文件校验：存在、是 MP4、不超过 256 MB。"""
    try:
        size = path.stat().st_size
    except OSError as exc:
        return f"成片文件不可读：{exc}"
    if not path.is_file():
        return "成片不是普通文件"
    if size == 0:
        return "成片是空文件"
    if size > MAX_VIDEO_BYTES:
        return f"成片 {size} 字节，超过 256 MB"
    try:
        with path.open("rb") as handle:
            header = handle.read(12)
    except OSError as exc:
        return f"成片文件不可读：{exc}"
    if len(header) < 12 or header[4:8] != b"ftyp":
        return "成片不是有效的 MP4 文件"
    return ""
