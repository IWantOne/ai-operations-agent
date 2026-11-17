"""ERP 摄影需求接口：分页拉取未开始需求、上传成片、回填完成状态与失败原因。

契约来自旧系统 ErpVideoClient：应用凭据走 X-App-Id / X-App-Secret，不使用额外 Token；
回填只写交付字段（完成状态、成片地址、存储路径、失败原因），不重复提交身份字段。
"""
import hashlib
import json
from urllib.parse import quote, urlparse

from ...tools.effiseller import build_client

PREFIX = "/api/open/erp/system/design/ai-video-requirements"
PENDING = "未开始"
DONE = "已完成"
FAILED = "失败"
PAGE_SIZE = 200


class RequirementGone(RuntimeError):
    """ERP 已删除该需求（业务码 404），本地要跟着收口，不能当接口故障重试。"""


def build(manager):
    """每次调用重新读取「配置 → 工具」里的智易飞凭据，保存后立即生效。"""
    return build_client(manager)


def _data(response):
    body = response.get("body")
    if not isinstance(body, dict):
        raise RuntimeError(f"ERP 返回不是对象：{str(body)[:300]}")
    code = body.get("code")
    if code == 404:
        raise RequirementGone(str(body.get("message") or "该需求在智易飞已不存在"))
    if code != 0:
        raise RuntimeError(f"ERP 接口失败（code={code}）：{str(body.get('message') or body)[:300]}")
    data = body.get("data")
    return data if isinstance(data, dict) else {}


def record_id(value):
    text = str(value or "").strip()
    if not text.isdigit() or text.startswith("0") or len(text) > 19:
        raise ValueError(f"ERP 需求编号无效：{text or '空'}")
    return text


def pending(client, max_pages=100):
    """读取全部「未开始」需求；分页没读全时抛错，不拿短页当结尾。"""
    rows, seen, skipped = [], set(), []
    for page in range(1, int(max_pages) + 1):
        path = (f"{PREFIX}/page?pageNum={page}&pageSize={PAGE_SIZE}"
                f"&completionStatus={quote(PENDING)}")
        data = _data(client.api("GET", path))
        items = data.get("list")
        if not isinstance(items, list):
            raise RuntimeError("ERP 分页响应缺少需求列表，本次不登记任何需求")
        total = data.get("total")
        before = len(seen)
        for row in items:
            rid = record_id(row.get("id"))
            if rid in seen:
                skipped.append(f"{rid} 重复")
                continue
            if row.get("completionStatus") != PENDING:
                skipped.append(f"{rid} {row.get('completionStatus')}")
                continue
            seen.add(rid)
            rows.append(row)
        if isinstance(total, int) and total >= 0:
            if len(seen) + len(skipped) >= total:
                return rows
            if len(seen) == before:
                raise RuntimeError(f"ERP 分页未继续，只读到 {len(seen)}/{total} 条，本次不登记")
        elif len(seen) == before or len(items) < PAGE_SIZE:
            return rows
    raise RuntimeError("ERP 分页超过 100 页仍未读完，本次不登记")


def detail(client, requirement_id):
    data = _data(client.api("GET", f"{PREFIX}/{record_id(requirement_id)}"))
    if str(data.get("id")) != str(requirement_id):
        raise RuntimeError("ERP 需求身份不一致：回读编号与请求编号不同")
    return data


def upload(client, file_path, timeout=None):
    """上传成片，返回 (url, storageKey)。没有有效回执就抛错，不盲目重传。"""
    response = client.upload(f"{PREFIX}/upload", file_path, timeout=timeout)
    data = _data(response)
    url, key = str(data.get("url") or ""), str(data.get("storageKey") or "")
    if not key or len(key) > 4000:
        raise RuntimeError("上传响应缺少有效 storageKey，需核对原上传，不能盲目重传")
    return url, key


def complete(client, requirement_id, url, storage_key):
    """把成片写回需求并回读核验；ERP 已完成且成片不同则拒绝覆盖。"""
    current = detail(client, requirement_id)
    status = current.get("completionStatus")
    if status == DONE:
        if (url == current.get("videoUrl") and storage_key == current.get("videoStorageKey")):
            return {"applied": False, "reason": "ERP 已完成且成片一致，未重复提交"}
        raise RuntimeError("ERP 需求已完成且成片不同，按规则不覆盖已有结果")
    body = {"completionStatus": DONE, "videoUrl": url, "videoStorageKey": storage_key}
    if str(current.get("failReason") or "").strip():
        body["failReason"] = None
    client.api("PUT", f"{PREFIX}/{record_id(requirement_id)}", body)
    readback = detail(client, requirement_id)
    if not (readback.get("completionStatus") == DONE
            and readback.get("videoUrl") == url
            and readback.get("videoStorageKey") == storage_key):
        raise RuntimeError("ERP 回读未确认成片地址、存储路径及完成状态，保留记录待重试")
    return {"applied": True}


def fail(client, requirement_id, reason):
    """把无法制作的原因写回 ERP（失败状态 + 原因），同样回读核验。"""
    text = str(reason or "").strip()
    if not 1 <= len(text) <= 500:
        raise ValueError("失败原因须为 1–500 字的说明")
    current = detail(client, requirement_id)
    if current.get("completionStatus") == DONE:
        raise RuntimeError("ERP 需求已完成，不再写入失败原因")
    if current.get("completionStatus") == FAILED and str(current.get("failReason") or "") == text:
        return {"applied": False, "reason": "ERP 已是同一失败原因，未重复提交"}
    client.api("PUT", f"{PREFIX}/{record_id(requirement_id)}",
               {"failReason": text, "completionStatus": FAILED})
    readback = detail(client, requirement_id)
    if readback.get("completionStatus") != FAILED or str(readback.get("failReason") or "") != text:
        raise RuntimeError("ERP 回读未确认失败原因及失败状态，保留记录待重试")
    return {"applied": True}


def fingerprint(values):
    identity = {key: values.get(key) for key in ("id", "asin", "site", "country", "videoType", "videoRatio")}
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def video_url(value):
    text = str(value or "").strip()
    parsed = urlparse(text)
    if (len(text) > 4000 or parsed.scheme != "https" or not parsed.hostname
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError("成片地址必须为有效 HTTPS 链接")
    return text
