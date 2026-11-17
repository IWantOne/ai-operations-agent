"""反馈管理器的页内接口：按订单号找反馈、查移除申请状态。

在已登录的店铺窗口里直接调用 Seller Central 自己的 /fbmapi 接口，
不依赖反馈列表是否渲染出来，也不用按订单号在页面上翻页找行。
"""
import json

FIND_JS = r"""(async () => {
  const order = __ORDER__;
  const meta = await (await fetch('/fbmapi/v1/metadata', {headers: {accept: 'application/json'}})).json();
  const token = meta && meta.csrfToken ? meta.csrfToken : '';
  const headers = {accept: 'application/json', 'x-requested-with': 'XMLHttpRequest',
                   'anti-csrftoken-a2z': token};
  for (let page = 0; page < __PAGES__; page += 1) {
    const url = '/fbmapi/v1/feedbacks?pageNumber=' + page + '&pageSize=20'
      + '&fromRating=1&toRating=5&sortBy=Date&descendingOrder=true'
      + '&includePartiallySuppressed=true&excludeTTRFeedback=false&lastEvaluatedKey=';
    const response = await fetch(url, {headers: headers});
    if (response.status !== 200) return JSON.stringify({error: 'HTTP ' + response.status});
    const data = await response.json();
    const rows = data.feedbacks || [];
    const hit = rows.find((row) => row.orderId === order);
    if (hit) {
      return JSON.stringify({feedbackId: hit.feedbackId, rating: hit.numericRating,
        text: String(hit.feedbackText || '').slice(0, 300)});
    }
    if (rows.length < 20) break;
  }
  return JSON.stringify({});
})()"""

REMOVAL_JS = r"""(async () => {
  const meta = await (await fetch('/fbmapi/v1/metadata', {headers: {accept: 'application/json'}})).json();
  const token = meta && meta.csrfToken ? meta.csrfToken : '';
  const response = await fetch('/fbmapi/v1/feedbacks/' + __ID__ + '/removal', {
    credentials: 'include',
    headers: {accept: 'application/json', 'x-requested-with': 'XMLHttpRequest', 'anti-csrftoken-a2z': token}});
  if (response.status !== 200) return JSON.stringify({error: 'HTTP ' + response.status});
  return JSON.stringify(await response.json());
})()"""

SUBMIT_JS = r"""(async () => {
  const meta = await (await fetch('/fbmapi/v1/metadata', {headers: {accept: 'application/json'}})).json();
  const token = meta && meta.csrfToken ? meta.csrfToken : '';
  const response = await fetch('/fbmapi/v1/feedbacks/' + __ID__ + '/removal', {
    method: 'POST',
    credentials: 'include',
    headers: {'content-type': 'application/json', 'accept': 'application/json',
              'x-requested-with': 'XMLHttpRequest', 'anti-csrftoken-a2z': token},
    body: JSON.stringify({reasonCode: __REASON__, subReasonCode: __SUB__}),
  });
  const text = await response.text();
  return JSON.stringify({status: response.status, body: text.slice(0, 500)});
})()"""

# 页面分类（codex）→ 亚马逊申请原因代码；见 feedback-manager 前端 REASON_TO_I18N_KEY / SUB_REASON。
REASON_CODES = {
    "product_review": ("PRODUCT_FEEDBACK", "REFERENCES_DIFFERENT_SELLER"),
    "fba_delivery": ("DELIVERY_RELATED_FEEDBACK", "AMAZON_SHIPPING_SERVICES"),
    "obscene": ("INAPPROPRIATE_FEEDBACK", "OBSCENE_OR_PROFANE_LANGUAGE"),
    "pii": ("INAPPROPRIATE_FEEDBACK", "PERSONALLY_IDENTIFIABLE_INFORMATION"),
}


def _read(value, what):
    data = json.loads(value) if isinstance(value, str) else (value or {})
    if not isinstance(data, dict):
        raise RuntimeError(f"{what}返回了无法解析的结果")
    if data.get("error"):
        raise RuntimeError(f"{what}返回 {data['error']}")
    return data


CONTEXT_JS = r"""(async () => {
  const response = await fetch('/fbmapi/v1/metadata', {headers: {accept: 'application/json'}});
  if (response.status !== 200) return JSON.stringify({error: 'HTTP ' + response.status});
  const data = await response.json();
  return JSON.stringify({marketplaceId: data.marketplaceId, merchantId: data.merchantId,
    language: data.languageOfPreference});
})()"""


async def context(ctx, shop):
    """当前页面所属站点（亚马逊自己的 marketplaceId，与显示语言无关）。"""
    value = await ctx.tool("browser.evaluate", shop=shop, expression=CONTEXT_JS, await_promise=True)
    return _read(value, "站点信息接口")


async def find(ctx, shop, order_id, pages=25):
    """按订单号找反馈；找不到返回 None，接口异常抛出可读原因。"""
    expression = FIND_JS.replace("__ORDER__", json.dumps(order_id)).replace("__PAGES__", str(int(pages)))
    value = await ctx.tool("browser.evaluate", shop=shop, expression=expression, await_promise=True)
    data = _read(value, "反馈列表接口")
    return data or None


async def removal(ctx, shop, feedback_id):
    """查这条反馈的移除申请：有 caseId 说明亚马逊那边已经有结论或正在处理。"""
    expression = REMOVAL_JS.replace("__ID__", json.dumps(feedback_id))
    value = await ctx.tool("browser.evaluate", shop=shop, expression=expression, await_promise=True)
    return _read(value, "移除申请查询接口")


async def submit(ctx, shop, feedback_id, reason=None):
    """按页面分类结果提交移除申请；返回接口原始状态与正文。"""
    reason_code, sub_code = REASON_CODES.get(reason or "", ("MY_REASON_IS_NOT_LISTED", "OTHER"))
    expression = (SUBMIT_JS.replace("__ID__", json.dumps(feedback_id))
                  .replace("__REASON__", json.dumps(reason_code))
                  .replace("__SUB__", json.dumps(sub_code)))
    value = await ctx.tool("browser.evaluate", shop=shop, expression=expression, await_promise=True)
    return _read(value, "移除申请提交接口")
