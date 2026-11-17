"""Amazon 预签名地址下载：只做 HTTP 传输，不判断业务结果。

官方模板、报告等由 Amazon 直接签发短时链接，不带我们的应用凭据；
调用方负责校验内容与哈希。
"""
import urllib.error
import urllib.request


def download(url, timeout=120):
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("下载地址必须是 HTTPS")
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return {"status": response.status, "body": response.read()}
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"下载失败：HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"下载失败：{exc.reason}") from exc
