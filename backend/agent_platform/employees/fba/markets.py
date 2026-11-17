"""FBA 站点与市场编号：沿用旧系统已核对过的对应关系。"""

# 成本页市场名 → SP-API 市场编号（旧系统 fba_market_learning.MPIDS）
MPIDS = dict(zip(
    "US UK DE FR JP CA IT ES NL MX SE PL AE SA BR BE TR IE AU".split(),
    ("ATVPDKIKX0DER A1F83G8C2ARO7P A1PA6795UKMFR9 A13V1IB3VIYZZH A1VC38T7YXB528 "
     "A2EUQ1WTGCTBG2 APJ6JRA9NG5V4 A1RKKUPIHCS9HS A1805IZSGTT6HS A1AM78C64UM0Y8 "
     "A2NODRKZP88ZB9 A1C3SOZRARQ6R3 A2VIGQ35RCS4UG A17E79C6D8DWNP A2Q3Y263D00KWC "
     "AMEN7PMS3EDWL A33AVAJ2PDY3EV A28R8C7NBKEWEA A39IBJ37TRP1C6").split()))

# ERP 店铺列表里的市场名（中文）→ 站点代码
NAMES = {
    "美国": "US", "加拿大": "CA", "墨西哥": "MX", "英国": "UK", "德国": "DE",
    "法国": "FR", "意大利": "IT", "西班牙": "ES", "荷兰": "NL", "瑞典": "SE",
    "波兰": "PL", "比利时": "BE", "土耳其": "TR", "日本": "JP", "澳大利亚": "AU",
    "爱尔兰": "IE", "沙特阿拉伯": "SA", "阿联酋": "AE", "巴西": "BR",
}


def site_code(value):
    """把成本页市场名或 ERP 市场名归一成站点代码。"""
    text = str(value or "").strip()
    if not text:
        return ""
    first = text.split()[0]
    if first.upper() in MPIDS:
        return first.upper()
    return NAMES.get(first, NAMES.get(text, ""))
