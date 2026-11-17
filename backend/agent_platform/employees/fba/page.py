"""FBA 成本页只读脚本：读市场/商户目录、成本候选与跨来源回读。

只发同源 GET，不点页面、不提交、不导出模板；所有参数都来自页面自身的会话。
"""
from urllib.parse import urlsplit

CATALOG = r"""(async () => {
  if (!/^https:\/\/sellercentral(-japan)?\.amazon\./.test(location.origin))
    throw Error('SELLER_SESSION_REQUIRED');
  const dropdown = document.querySelector('kat-dropdown[data-cy="marketplace-dropdown"]');
  if (!dropdown) {
    if (/\/ap\/(mfa|signin)|validateCaptcha/.test(location.href)) throw Error('STORE_LOGIN_REQUIRED');
    throw Error('COST_PAGE_REQUIRED');
  }
  const api = location.origin + '/inventory-reimbursement/api/v1';
  const response = await fetch(api + '/marketplaceMerchants', {credentials: 'include'});
  if (response.status !== 200) throw Error('CATALOG_READ_FAILED_' + response.status);
  const body = await response.json();
  const marketplaces = (body.marketplaceMerchantsList || []).map((entry) => ({
    id: String((entry.marketplace || {}).id || ''),
    label: String((entry.marketplace || {}).name || (entry.marketplace || {}).countryCode || ''),
    merchants: [...new Set((entry.merchants || []).map((m) => String(m.id || '')))].filter(Boolean)
  })).filter((entry) => entry.id);
  const current = String(dropdown.value || '');
  const entry = marketplaces.find((item) => item.id === current);
  const selected = entry ? [...new Set([...document.querySelectorAll('kat-dropdown')]
    .filter((node) => node.getClientRects().length && entry.merchants.includes(String(node.value)))
    .map((node) => String(node.value)))] : [];
  return JSON.stringify({origin: location.origin, current, selected, marketplaces});
})()"""

# 站点控件在 shadow 里的 .select-header，选项在 light DOM；只点页面，不改域名。
SELECT_MARKET = r"""(async () => {
  const input = __INPUT__;
  const dropdown = document.querySelector('kat-dropdown[data-cy="marketplace-dropdown"]');
  if (!dropdown) {
    if (/\/ap\/(mfa|signin)|validateCaptcha/.test(location.href)) throw Error('STORE_LOGIN_REQUIRED');
    throw Error('COST_PAGE_REQUIRED');
  }
  const target = String(input.marketplaceId);
  if (String(dropdown.value) === target) return JSON.stringify({changed: false, value: target});
  const option = [...dropdown.querySelectorAll('kat-option')]
    .find((node) => String(node.getAttribute('value')) === target);
  if (!option) throw Error('MARKET_NOT_IN_CATALOG');
  const click = (node) => {
    for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
      node.dispatchEvent(new MouseEvent(type, {bubbles: true, cancelable: true, composed: true, view: window}));
    }
  };
  const head = dropdown.shadowRoot && dropdown.shadowRoot.querySelector('.select-header');
  if (!head) throw Error('SELECT_HEADER_MISSING');
  click(head);
  await new Promise((resolve) => setTimeout(resolve, 1200));
  const shown = [...dropdown.querySelectorAll('kat-option')].filter((node) => node.getClientRects().length);
  const row = shown.find((node) => String(node.getAttribute('value')) === target);
  if (!row) throw Error('MARKET_ROW_NOT_CLICKABLE');
  click(row);
  await new Promise((resolve) => setTimeout(resolve, 3000));
  return JSON.stringify({changed: true, expected: target,
    value: dropdown.isConnected ? String(dropdown.value) : '',
    signin: /\/ap\/(mfa|signin)|validateCaptcha/.test(location.href),
    otp: !!document.querySelector('#auth-mfa-otpcode, input[name="otpCode"], #cvf-input-code, #auth-select-device-form, #auth-mfa-form'),
    url: location.href});
})()"""

SCOPE = r"""(async () => {  const input = __INPUT__;
  const dropdown = document.querySelector('kat-dropdown[data-cy="marketplace-dropdown"]');
  if (!dropdown) {
    if (/\/ap\/(mfa|signin)|validateCaptcha/.test(location.href)) throw Error('STORE_LOGIN_REQUIRED');
    throw Error('COST_PAGE_REQUIRED');
  }
  if (String(dropdown.value) !== String(input.marketplaceId)) throw Error('MARKETPLACE_NOT_SELECTED');
  const api = location.origin + '/inventory-reimbursement/api/v1';
  const catalogResponse = await fetch(api + '/marketplaceMerchants', {credentials: 'include'});
  if (catalogResponse.status !== 200) throw Error('CATALOG_READ_FAILED_' + catalogResponse.status);
  const catalog = await catalogResponse.json();
  const entry = (catalog.marketplaceMerchantsList || []).find(
    (item) => String((item.marketplace || {}).id) === String(input.marketplaceId));
  const merchants = [...new Set(((entry || {}).merchants || []).map((m) => String(m.id || '')))].filter(Boolean);
  if (!merchants.includes(String(input.merchantId))) throw Error('MERCHANT_NOT_IN_CATALOG');
  if (merchants.length > 1) {
    const selected = [...new Set([...document.querySelectorAll('kat-dropdown')]
      .filter((node) => node.getClientRects().length && merchants.includes(String(node.value)))
      .map((node) => String(node.value)))];
    if (selected.length !== 1 || selected[0] !== String(input.merchantId)) throw Error('UNIQUE_LIVE_MERCHANT_REQUIRED');
  }
  return JSON.stringify({marketplaceNumericId: String(dropdown.value), merchants});
})()"""

SUMMARY = r"""(async () => {  const input = __INPUT__;
  const api = location.origin + '/inventory-reimbursement/api/v1';
  const items = [];
  let total = null;
  let pages = 0;
  for (let page = 1; page <= input.maxPages; page++) {
    const url = new URL(api + '/cost-management/inventoryCostSummary');
    url.searchParams.set('marketplaceId', input.marketplaceId);
    url.searchParams.set('merchantCustomerId', input.merchantId);
    url.searchParams.set('pageNumber', String(page));
    url.searchParams.set('pageSize', '100');
    url.searchParams.set('costValueSource', 'AMAZON');
    url.searchParams.set('status', 'NO_UPDATE_REQUESTED');
    const response = await fetch(url.href, {credentials: 'include'});
    if (response.status !== 200) throw Error('SUMMARY_READ_FAILED_' + response.status);
    const body = await response.json();
    const rows = body.inventoryCostItems || [];
    if (!Array.isArray(rows)) throw Error('SUMMARY_SCHEMA_CHANGED');
    if (Number.isInteger(body.totalCount)) {
      if (total !== null && total !== body.totalCount) throw Error('SUMMARY_TOTAL_CHANGED');
      total = body.totalCount;
    }
    pages = page;
    items.push(...rows);
    if (rows.length < 100 || (total !== null && items.length >= total)) break;
  }
  return JSON.stringify({marketplaceId: input.marketplaceId, merchantId: input.merchantId,
    total, pages, items, url: location.origin + '/cost-management/inventoryCostSummary'});
})()"""

REPORT = r"""(async () => {
  const input = __INPUT__;
  const meta = document.querySelector('meta[name="anti-csrftoken-a2z"]');
  const token = meta && meta.getAttribute('content');
  if (!token) throw Error('CSRF_TOKEN_REQUIRED');
  const api = location.origin + '/inventory-reimbursement/api/v1';
  const url = new URL(api + '/cost-management/fnskuReportForBulkUpdate');
  url.searchParams.set('marketplaceId', input.marketplaceId);
  url.searchParams.set('merchantCustomerId', input.merchantId);
  url.searchParams.set('language', input.language || document.documentElement.lang || 'en_US');
  const response = await fetch(url.href, {credentials: 'include',
    headers: {'anti-csrftoken-a2z': token, accept: 'application/json'}});
  const text = await response.text();
  let body = null;
  try { body = JSON.parse(text); } catch (error) { body = null; }
  if (!body) throw Error('REPORT_RESPONSE_NOT_JSON');
  if (response.status !== 200) throw Error('REPORT_HTTP_' + response.status);
  return JSON.stringify({requestUrl: url.href, status: response.status,
    readyToDownload: body.readyToDownload === true,
    location: typeof body.location === 'string' ? body.location : null,
    observedAt: new Date().toISOString()});
})()"""

STAGE = r"""(() => {
  const key = __KEY__, offset = __OFFSET__, chunk = __CHUNK__;
  window.__fbaUpload = window.__fbaUpload || {};
  if (offset === 0) {
    if (window.__fbaUpload[key]) throw Error('TRANSFER_ALREADY_EXISTS');
    window.__fbaUpload[key] = {parts: [], length: 0};
  }
  const buffer = window.__fbaUpload[key];
  if (!buffer || buffer.length !== offset) throw Error('TRANSFER_OFFSET_MISMATCH');
  buffer.parts.push(chunk);
  buffer.length += chunk.length;
  return JSON.stringify({received: buffer.length});
})()"""

UPLOAD = r"""(async () => {
  const input = __INPUT__;
  const buffer = window.__fbaUpload && window.__fbaUpload[input.key];
  const encoded = buffer && buffer.parts ? buffer.parts.join('') : null;
  delete (window.__fbaUpload || {})[input.key];
  if (typeof encoded !== 'string' || encoded.length !== input.encoded)
    throw Error('TRANSFER_INCOMPLETE');
  const meta = document.querySelector('meta[name="anti-csrftoken-a2z"]');
  const token = meta && meta.getAttribute('content');
  if (!token) throw Error('CSRF_TOKEN_REQUIRED');
  const binary = atob(encoded);
  if (binary.length !== input.bytes) throw Error('TRANSFER_LENGTH_MISMATCH');
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
  const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)))
    .map((x) => x.toString(16).padStart(2, '0')).join('');
  if (digest !== input.sha256) throw Error('TRANSFER_HASH_MISMATCH');
  const api = location.origin + '/inventory-reimbursement/api/v1';
  const presign = new URL(api + '/cost-management/getPresignedS3UrlForBulkUpdate');
  presign.searchParams.set('marketplaceId', input.marketplaceId);
  presign.searchParams.set('merchantCustomerId', input.merchantId);
  presign.searchParams.set('batchId', input.batchId);
  let response = await fetch(presign.href, {credentials: 'include',
    headers: {'anti-csrftoken-a2z': token, accept: 'application/json'}});
  const presignStatus = response.status;
  const presignText = await response.text();
  let target = null;
  try { target = JSON.parse(presignText).presignedS3Url; } catch (error) { target = null; }
  if (typeof target !== 'string' || !target) throw Error('UPLOAD_TARGET_MISSING');
  response = await fetch(target, {method: 'PUT', body: bytes, headers: {
    'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}});
  if (response.status !== 200) throw Error('UPLOAD_HTTP_' + response.status);
  return JSON.stringify({presignStatus, putStatus: response.status, bytes: bytes.length,
    sha256: digest, observedAt: new Date().toISOString()});
})()"""

# 审批通过后商品来源从 AMAZON 翻转为 SELLER，只查原过滤视图会表现为“提交后消失”。
# 两个来源都扫，并保留命中页的原始响应作为回执。
READBACK = r"""(async () => {
  const input = __INPUT__;
  const dropdown = document.querySelector('kat-dropdown[data-cy="marketplace-dropdown"]');
  if (!dropdown) {
    if (/\/ap\/(mfa|signin)|validateCaptcha/.test(location.href)) throw Error('STORE_LOGIN_REQUIRED');
    throw Error('COST_PAGE_REQUIRED');
  }
  if (String(dropdown.value) !== String(input.marketplaceId)) throw Error('MARKETPLACE_NOT_SELECTED');
  const api = location.origin + '/inventory-reimbursement/api/v1';
  const wanted = input.fnskus;
  const found = {};
  const receipts = {};
  const truncated = [];
  let scanned = 0;
  for (const source of ['AMAZON', 'SELLER']) {
    for (let page = 1; page <= input.maxPages; page++) {
      const url = new URL(api + '/cost-management/inventoryCostSummary');
      url.searchParams.set('marketplaceId', input.marketplaceId);
      url.searchParams.set('merchantCustomerId', input.merchantId);
      url.searchParams.set('pageNumber', String(page));
      url.searchParams.set('pageSize', '100');
      url.searchParams.set('costValueSource', source);
      const response = await fetch(url.href, {credentials: 'include'});
      if (response.status !== 200) throw Error('READBACK_FETCH_FAILED_' + response.status);
      const body = await response.json();
      const rows = body.inventoryCostItems || [];
      scanned += rows.length;
      let hit = false;
      for (const row of rows) {
        if (!wanted.includes(row.fnsku) || found[row.fnsku]) continue;
        hit = true;
        const status = row.latestCostStatus || {};
        found[row.fnsku] = {fnsku: row.fnsku, asin: row.asin, msku: row.msku,
          rmsCost: row.rmsCost, rmsCostProvidedBy: row.rmsCostProvidedBy,
          rmsCostCurrencyCode: row.rmsCostCurrencyCode, lastUpdatedDate: row.lastUpdatedDate,
          status: status.status, disputedCost: status.disputedCost === undefined ? null : status.disputedCost,
          disputeId: status.disputeId || null, costValueSource: source,
          receiptKey: source + ':' + page};
      }
      if (hit) receipts[source + ':' + page] = {url: url.href, status: response.status, body, observedAt: new Date().toISOString()};
      if (rows.length < 100) break;
      if (page === input.maxPages) truncated.push(source);
    }
  }
  return JSON.stringify({found, receipts, missing: wanted.filter((fnsku) => !found[fnsku]),
    scannedItems: scanned, truncatedSources: truncated, observedAt: new Date().toISOString()});
})()"""


def seller_origin(url):
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or not parts.hostname:
        return ""
    if not parts.hostname.startswith("sellercentral"):
        return ""
    return f"https://{parts.hostname}"
