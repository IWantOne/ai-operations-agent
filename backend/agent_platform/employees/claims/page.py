"""页面内只读脚本：在已登录的 Seller Central 标签里读身份、资格和差异全量。

旧系统用同一个思路（read-session.js / shipment-claim-probe.js）；这里只保留读取，
身份与数量比较放在 Python 侧，页面脚本只负责如实返回原始数据。
"""

READ = r"""(async () => {
  const input = __INPUT__;
  if (location.origin !== input.origin) throw Error('ORIGIN_MISMATCH');
  async function get(path) {
    const response = await fetch(path, {credentials: 'include', signal: AbortSignal.timeout(15000)});
    if (!response.ok || response.redirected) throw Error('READ_FAILED_' + response.status);
    return response.json();
  }
  const identity = await get('/account-switcher/global-and-regional-account/merchantMarketplace?');
  const regional = identity.regionalAccount || {};
  const who = {
    merchantId: (regional.ids || {}).mons_sel_dir_mcid,
    marketplaceId: (regional.ids || {}).mons_sel_mkid,
    storeName: (identity.globalAccount || {}).label,
    site: regional.countryCode,
    origin: location.origin
  };
  const shipment = encodeURIComponent(input.shipmentId);
  const eligibility = await get('/fba/wmsr/eligibilities/' + shipment + '?withInquiry=true&withDiscrepancies=true');
  const items = [];
  let total = null;
  for (let index = 0; index < 5000;) {
    const page = await get('/fba/wmsr/discrepancies/' + shipment +
      '?filter=DISCREPANCY&index=' + index + '&pageSize=50&isOrderAscending=true&orderBy=MSKU');
    if (!Number.isInteger(page.totalRecords) || !Array.isArray(page.items) ||
        (total !== null && total !== page.totalRecords))
      throw Error('DISCREPANCY_PAGINATION_CHANGED');
    total = page.totalRecords;
    items.push(...page.items);
    if (items.length === total) break;
    if (!page.items.length || !Number.isInteger(page.pageSize) || page.pageSize <= 0 ||
        page.items.length !== page.pageSize || items.length > total)
      throw Error('DISCREPANCY_PAGINATION_INCOMPLETE');
    index += page.pageSize;
  }
  if (items.length !== total) throw Error('DISCREPANCY_PAGINATION_INCOMPLETE');
  const after = await get('/account-switcher/global-and-regional-account/merchantMarketplace?');
  const afterRegional = after.regionalAccount || {};
  if ((afterRegional.ids || {}).mons_sel_dir_mcid !== who.merchantId ||
      (afterRegional.ids || {}).mons_sel_mkid !== who.marketplaceId ||
      afterRegional.countryCode !== who.site || location.origin !== who.origin)
    throw Error('IDENTITY_CHANGED');
  return JSON.stringify({identity: who, eligibility, items, total});
})()"""

INQUIRY = r"""(async () => {
  const shipment = encodeURIComponent(__SHIPMENT__);
  const response = await fetch('/fba/wmsr/inquiries/' + shipment + '?eligibility=false',
    {credentials: 'include', signal: AbortSignal.timeout(15000)});
  if (!response.ok || response.redirected) throw Error('READBACK_FAILED');
  const value = await response.json();
  return JSON.stringify({inquiryStatus: value.inquiryStatus, caseId: value.caseId ? String(value.caseId) : null,
    inquiryText: typeof value.inquiryText === 'string' ? value.inquiryText : null});
})()"""

# 草稿写入：只允许 reason / text / upload 三种，绝不包含最终提交。
WRITE = r"""(async () => {
  const input = __INPUT__;
  const base = '/fba/wmsr/';
  const shipment = encodeURIComponent(input.shipmentId);
  async function get(path, json = true) {
    const response = await fetch(path, {credentials: 'include', signal: AbortSignal.timeout(15000)});
    if (!response.ok || response.redirected) throw Error('READ_FAILED_' + response.status);
    return json ? response.json() : response.text();
  }
  async function csrfToken() {
    const html = await get(base + 'csrf', false);
    const token = new DOMParser().parseFromString(html, 'text/html')
      .querySelector('meta[name="csrf-token"]')?.content;
    if (!token) throw Error('CSRF_MISSING');
    return token;
  }
  async function write(path, method, body, json = true) {
    const allowed = (method === 'PUT' && [base + 'inquiries/' + shipment,
      base + 'inquiries/' + shipment + '/items'].includes(path)) ||
      (method === 'POST' && path === '/fba/wmsr-document-upload');
    if (!allowed) throw Error('FINAL_SUBMISSION_FORBIDDEN');
    const token = await csrfToken();
    const response = await fetch(path, {
      method, credentials: 'include', redirect: 'error',
      headers: json ? {'anti-csrftoken-a2z': token, 'content-type': 'application/json'}
        : {'anti-csrftoken-a2z': token},
      body: json ? JSON.stringify(body) : body,
      signal: AbortSignal.timeout(35000)
    });
    const result = await response.json();
    if (!response.ok || result.statusCode || result.errorMessage)
      throw Error('DRAFT_WRITE_REJECTED_' + response.status);
    return {httpStatus: response.status};
  }
  const inquiry = await get(base + 'inquiries/' + shipment + '?eligibility=false');
  if (inquiry.inquiryStatus !== 'OPEN' || inquiry.caseId) throw Error('SHIPMENT_NOT_OPEN_FOR_DRAFT');
  let receipt = null;
  if (input.action === 'reason') {
    // 亚马逊这个下拉只有两个有效值：ACK（承认/无需操作）和 UNKNOWN（请求调查）。
    // 短缺行用 UNKNOWN；多收行用 ACK，否则预览页会因为没有状态而不渲染提交按钮。
    const code = input.reasonCode || 'UNKNOWN';
    if (code !== 'ACK' && code !== 'UNKNOWN') throw Error('INVALID_REASON_CODE');
    const page = await get(base + 'discrepancies/' + shipment +
      '?filter=DISCREPANCY&index=0&pageSize=50&isOrderAscending=true&orderBy=MSKU');
    const row = (page.items || []).find(x => x.merchantSKU === input.merchantSku);
    if (!row) throw Error('REASON_TARGET_NOT_FOUND');
    if (row.reasonCode === code) receipt = {alreadySaved: true};
    else if (row.reasonCode) throw Error('EXISTING_REASON_CONFLICT');
    else receipt = await write(base + 'inquiries/' + shipment + '/items', 'PUT',
      {merchantSku: row.merchantSKU, fnsku: row.fnsku, asin: row.asin, reasonCode: code});
  } else if (input.action === 'text') {
    if (!input.claimText || input.claimText.length > 1000 || /\{\{/.test(input.claimText))
      throw Error('INVALID_CLAIM_TEXT');
    // 有新文案就用新文案：草稿里已有旧文案时直接覆盖，不再因冲突卡住。
    receipt = inquiry.inquiryText === input.claimText ? {alreadySaved: true}
      : await write(base + 'inquiries/' + shipment, 'PUT', {inquiryText: input.claimText});
  } else if (input.action === 'upload') {
    const file = input.file;
    const existing = await get(base + 'document-requirements/' + shipment + '?evaluateOption=ALL');
    const present = (existing.uploadedDocuments || []).some(x => x.name === file.name);
    if (present) {
      receipt = {alreadySaved: true};
    } else {
      const staged = window.__claimFiles && window.__claimFiles[file.sha256];
      if (!staged || !['INVOICE', 'POD'].includes(file.proofType)) throw Error('FILE_NOT_STAGED');
      const bytes = Uint8Array.from(atob(staged.join('')), c => c.charCodeAt(0));
      const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)))
        .map(x => x.toString(16).padStart(2, '0')).join('');
      if (digest !== file.sha256 || bytes.length !== file.bytes) throw Error('FILE_HASH_MISMATCH');
      const form = new FormData();
      form.append('shipmentID', shipment);
      form.append('proofType', file.proofType);
      form.append('file1', new Blob([bytes], {type: file.mediaType}), file.name);
      receipt = await write('/fba/wmsr-document-upload', 'POST', form, false);
      delete window.__claimFiles[file.sha256];
    }
  } else if (input.action !== 'read') throw Error('UNKNOWN_ACTION');
  const after = await get(base + 'inquiries/' + shipment + '?eligibility=false');
  const requirements = await get(base + 'document-requirements/' + shipment + '?evaluateOption=ALL');
  if (input.action === 'text' && after.inquiryText !== input.claimText) throw Error('TEXT_READBACK_MISMATCH');
  if (input.action === 'upload' && !(requirements.uploadedDocuments || []).some(
      x => x.name === input.file.name && x.size === input.file.bytes && x.proofType === input.file.proofType))
    throw Error('UPLOAD_READBACK_MISMATCH');
  return JSON.stringify({receipt, inquiry: {inquiryStatus: after.inquiryStatus,
    caseId: after.caseId ? String(after.caseId) : null, inquiryText: after.inquiryText},
    requirements, finalSubmissionAttempted: false});
})()"""

STAGE_FILE = r"""(() => {
  window.__claimFiles = window.__claimFiles || {};
  window.__claimFiles[__KEY__] = window.__claimFiles[__KEY__] || [];
  window.__claimFiles[__KEY__].push(__CHUNK__);
  return JSON.stringify({staged: true});
})()"""

PREVIEW = r"""(() => {
  const hosts = document.querySelectorAll('#submit-request-button');
  const button = hosts[0] && hosts[0].shadowRoot && hosts[0].shadowRoot.querySelector('button');
  return JSON.stringify({url: location.href, hosts: hosts.length,
    disabled: !button || button.disabled || hosts[0].hasAttribute('disabled')});
})()"""

CLICK_SUBMIT = r"""(() => {
  const hosts = document.querySelectorAll('#submit-request-button');
  const button = hosts[0] && hosts[0].shadowRoot && hosts[0].shadowRoot.querySelector('button');
  if (hosts.length !== 1 || !button || button.disabled || hosts[0].hasAttribute('disabled'))
    throw Error('SUBMIT_CONTROL_CHANGED');
  button.click();
  return JSON.stringify({clicked: true});
})()"""
