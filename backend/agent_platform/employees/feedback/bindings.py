"""差评页面地址：站点 → Seller Central 反馈页。

店铺 sid 到紫鸟账号的映射属于紫鸟模块（resources/directory.py），业务不在这里解析。
"""
from ...tools.sellercentral import feedback_url, host_for


def url_for(marketplace_id):
    host = host_for(marketplace_id)
    return feedback_url(host) if host else None
