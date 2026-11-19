// 仅用于 ?mock=1 的演示数据；真实页面只读 /api/state。截图时必须说明这是假数据。
const NOW = Math.floor(Date.now() / 1000);
const DAY_START = new Date(new Date().getFullYear(), new Date().getMonth(), new Date().getDate()).getTime() / 1000;

const employees = [
  { key: "erp_video", name: "摄影需求对接员", cron: "*/10 * * * *", needs_window: true },
  { key: "feedback", name: "差评员工", cron: "*/30 * * * *", needs_window: true },
  { key: "claims", name: "索赔数字员工", cron: "*/15 * * * *", needs_window: true },
  { key: "fba", name: "FBA 成本管控员", cron: "0 8 * * *", needs_window: true },
];

const details = [
  {
    id: 101, employee_key: "erp_video", business_key: "ERP-2026-118", label: "摄影需求",
    sid: "8801", shop_id: "27346594397085", queue_seq: 1, status: "FAILED", attempts: 3,
    last_result: "FAILED", reason: "提交后结果未确认，请人工核对", window_waits: 2,
    transient_rounds: 1, next_at: null, created_at: NOW - 7200, updated_at: NOW - 240,
    payload: { requirement_id: "ERP-2026-118", sku: "SKU-7781", market: "US" },
  },
  {
    id: 102, employee_key: "erp_video", business_key: "ERP-2026-121", label: "摄影需求",
    sid: "8801", shop_id: "27346594397085", queue_seq: 2, status: "NEEDS_REVIEW", attempts: 1,
    last_result: "NEEDS_REVIEW", reason: "素材缺少主图，需业务确认", window_waits: 0,
    transient_rounds: 0, next_at: null, created_at: NOW - 5400, updated_at: NOW - 600,
    payload: { requirement_id: "ERP-2026-121", sku: "SKU-9020", market: "US" },
  },
  {
    id: 103, employee_key: "erp_video", business_key: "ERP-2026-126", label: "摄影需求",
    sid: "8801", shop_id: "27346594397085", queue_seq: 3, status: "QUEUED", attempts: 0,
    last_result: "", reason: "窗口登录未完成", window_waits: 1, transient_rounds: 0,
    next_at: null, created_at: NOW - 300, updated_at: NOW - 120,
    payload: { requirement_id: "ERP-2026-126", sku: "SKU-9144", market: "US" },
  },
  {
    id: 104, employee_key: "feedback", business_key: "FB-7712", label: "差评处理",
    sid: "8802", shop_id: "27346594397086", queue_seq: 4, status: "RUNNING", attempts: 1,
    last_result: "", reason: "", window_waits: 0, transient_rounds: 0, next_at: null,
    created_at: NOW - 180, updated_at: NOW - 60,
    payload: { feedback_id: "FB-7712", rating: 2, asin: "B0MOCK001" },
  },
  {
    id: 105, employee_key: "feedback", business_key: "FB-7708", label: "差评处理",
    sid: "8802", shop_id: "27346594397086", queue_seq: 5, status: "SUCCEEDED", attempts: 1,
    last_result: "SUCCEEDED", reason: "", window_waits: 0, transient_rounds: 0, next_at: null,
    created_at: NOW - 3600, updated_at: NOW - 900,
    payload: { feedback_id: "FB-7708", rating: 1, asin: "B0MOCK002" },
  },
  {
    id: 106, employee_key: "claims", business_key: "CLM-4410", label: "索赔申请",
    sid: "8803", shop_id: "27346594397087", queue_seq: 6, status: "FAILED", attempts: 2,
    last_result: "FAILED", reason: "智易飞回填超时，已自动重试 1 轮", window_waits: 0,
    transient_rounds: 1, next_at: null, created_at: NOW - 4800, updated_at: NOW - 420,
    payload: { claim_id: "CLM-4410", shortage: 12, sku: "SKU-3301" },
  },
  {
    id: 107, employee_key: "claims", business_key: "CLM-4414", label: "索赔申请",
    sid: "8803", shop_id: "27346594397087", queue_seq: 7, status: "QUEUED", attempts: 0,
    last_result: "", reason: "", window_waits: 0, transient_rounds: 0, next_at: null,
    created_at: NOW - 240, updated_at: NOW - 240,
    payload: { claim_id: "CLM-4414", shortage: 5, sku: "SKU-3310" },
  },
  {
    id: 108, employee_key: "fba", business_key: "FBA-2201", label: "FBA 成本核查",
    sid: "8804", shop_id: "27346594397088", queue_seq: 8, status: "SUCCEEDED", attempts: 1,
    last_result: "SUCCEEDED", reason: "", window_waits: 0, transient_rounds: 0, next_at: null,
    created_at: NOW - 3000, updated_at: NOW - 1500,
    payload: { sku: "SKU-5520", cost: 7.4 },
  },
  {
    id: 109, employee_key: "fba", business_key: "FBA-2208", label: "FBA 成本核查",
    sid: "8804", shop_id: "27346594397088", queue_seq: 9, status: "QUEUED", attempts: 0,
    last_result: "", reason: "", window_waits: 0, transient_rounds: 0, next_at: null,
    created_at: NOW - 120, updated_at: NOW - 120,
    payload: { sku: "SKU-5531", cost: 9.1 },
  },
];

function batchesFor(id) {
  const common = (n, status, reason, result, checkpoint, start, finish) => ({
    id: n, status, result, reason, evidence: reason ? "页面截图与接口返回已存档" : "",
    checkpoint: JSON.stringify(checkpoint || {}), started_at: start, finished_at: finish,
    interrupted_at: null,
  });
  if (id === 101) {
    return [
      common(9001, "REQUEUED", "窗口登录未完成", "", { step: 1 }, NOW - 3000, null),
      common(9002, "REQUEUED", "提交后页面超时", "", { step: 3 }, NOW - 2000, null),
      common(9003, "FAILED", "提交后结果未确认，请人工核对", "FAILED", { step: 3 }, NOW - 900, NOW - 240),
    ];
  }
  if (id === 102) {
    return [common(9010, "NEEDS_REVIEW", "素材缺少主图，需业务确认", "NEEDS_REVIEW", { step: 2 }, NOW - 1200, NOW - 600)];
  }
  if (id === 103) return [];
  if (id === 104) return [common(9020, "RUNNING", "", "", { step: 1 }, NOW - 60, null)];
  if (id === 105) return [common(9021, "SUCCEEDED", "", "SUCCEEDED", {}, NOW - 1500, NOW - 900)];
  if (id === 106) {
    return [
      common(9030, "REQUEUED", "智易飞临时故障", "", { step: 2 }, NOW - 1600, null),
      common(9031, "FAILED", "智易飞回填超时，已自动重试 1 轮", "FAILED", { step: 2 }, NOW - 1000, NOW - 420),
    ];
  }
  if (id === 107) return [];
  if (id === 108) return [common(9040, "SUCCEEDED", "", "SUCCEEDED", {}, NOW - 2200, NOW - 1500)];
  return [];
}

function brief(row) {
  return {
    detail_id: row.id, employee: row.employee_key, business_key: row.business_key,
    sid: row.sid, status: row.status, reason: row.reason, attempts: row.attempts,
    window_waits: row.window_waits, transient_rounds: row.transient_rounds,
    payload: row.payload, updated_at: row.updated_at, last_result: row.last_result,
  };
}

function countsOf(rows) {
  const result = {};
  for (const employee of employees) {
    result[employee.key] = { QUEUED: 0, RUNNING: 0, SUCCEEDED_TODAY: 0, FAILED: 0, NEEDS_REVIEW: 0 };
  }
  for (const row of rows) {
    const bucket = result[row.employee_key] || (result[row.employee_key] = {
      QUEUED: 0, RUNNING: 0, SUCCEEDED_TODAY: 0, FAILED: 0, NEEDS_REVIEW: 0,
    });
    if (row.status in bucket) bucket[row.status] += 1;
    if (row.status === "SUCCEEDED" && row.updated_at >= DAY_START) bucket.SUCCEEDED_TODAY += 1;
  }
  return result;
}

let windows = [
  { id: 1, run_id: 5001, shop_id: "27346594397085", status: "ACTIVE", window_ref: "chrome-8801",
    requested_at: NOW - 900, acquired_at: NOW - 870, expires_at: NOW + 1800, released_at: null,
    error_message: "" },
  { id: 2, run_id: 5002, shop_id: "27346594397086", status: "CLOSING", window_ref: "chrome-8802",
    requested_at: NOW - 2400, acquired_at: NOW - 2300, expires_at: NOW - 60, released_at: null,
    error_message: "关闭确认超时：浏览器未响应" },
  { id: 3, run_id: 5003, shop_id: "27346594397087", status: "OPENING", window_ref: "",
    requested_at: NOW - 40, acquired_at: null, expires_at: null, released_at: null,
    error_message: "" },
];

const pulls = {
  erp_video: { id: 7, employee_key: "erp_video", started_at: NOW - 700, finished_at: NOW - 640,
    status: "SUCCEEDED", reason: "", evidence: "12 条" },
  feedback: { id: 8, employee_key: "feedback", started_at: NOW - 1900, finished_at: NOW - 1850,
    status: "FAILED", reason: "智易飞返回 502", evidence: "" },
  claims: { id: 9, employee_key: "claims", started_at: NOW - 950, finished_at: NOW - 910,
    status: "SUCCEEDED", reason: "", evidence: "5 条" },
  fba: null,
};

let settings = {
  framework: { concurrency: 5, detail_timeout_seconds: 2400, borrow_timeout_seconds: 300,
    window_lease_seconds: 3600, pull_timeout_seconds: 1800 },
  timing: { api_action_timeout_seconds: 60, login_wait_seconds: 40, browser_timeout_seconds: 30 },
  tools: { codex_command: "", codex_args: "" },
  integrations: {
    feishu: { label: "飞书", transport: "api", transports: ["api", "mcp"], base_url: "https://open.feishu.cn",
      auth: "token", token_path: "/open-apis/auth/v3/tenant_access_token/internal",
      token_field: "tenant_access_token", mcp_command: "", mcp_mode: "stdio", mcp_url: "",
      app_id: "", secret_set: false, mcp_key_set: false },
    lingxing: { label: "领星", transport: "api", transports: ["api", "mcp"], base_url: "https://openapi.lingxing.com",
      auth: "lingxing", token_path: "", token_field: "access_token", mcp_command: "",
      mcp_mode: "http", mcp_url: "https://openmcp.lingxing.com/mcp-servers/lingxing-mcp",
      app_id: "", secret_set: false, mcp_key_set: false },
    effiseller: { label: "智易飞", transport: "api", transports: ["api"], base_url: "https://test.effiseller.com",
      auth: "headers", token_path: "", token_field: "access_token", mcp_command: "",
      mcp_mode: "stdio", mcp_url: "", app_id: "", secret_set: false, mcp_key_set: false },
  },
  windows: { headless: false },
};

const logs = [
  { source: "resource_log", id: 31, occurred_at: NOW - 60, action: "FOREIGN_CLOSED",
    event_label: "关闭残留窗口", module: "resources", event_type: "window", provider: "ziniao",
    level: "INFO", call_id: "", content: JSON.stringify({ shop_id: "27346594397086",
      window_ref: "chrome-old-8802", at: NOW - 60, detail_id: 102, employee: "erp_video" }) },
  { source: "resource_log", id: 30, occurred_at: NOW - 180, action: "FOREIGN_CLOSED",
    event_label: "关闭残留窗口", module: "resources", event_type: "window", provider: "ziniao",
    level: "INFO", call_id: "", content: JSON.stringify({ shop_id: "27346594397087",
      window_ref: "chrome-old-8803", at: NOW - 180, detail_id: 106, employee: "claims" }) },
  { source: "execution_log", id: 22, occurred_at: NOW - 240, action: "DETAIL_FINISHED",
    event_label: "明细结算完成", module: "execution", event_type: "task", provider: "",
    level: "INFO", call_id: "", content: JSON.stringify({ detail_id: 101, employee: "erp_video",
      status: "FAILED", reason: "提交后结果未确认，请人工核对" }) },
  { source: "execution_log", id: 21, occurred_at: NOW - 640, action: "PULL_FINISHED",
    event_label: "定时拉取结束", module: "execution", event_type: "schedule", provider: "",
    level: "INFO", call_id: "", content: JSON.stringify({ employee: "erp_video", evidence: "12 条" }) },
];

const definitions = {
  modules: { system: "工作台系统", execution: "任务执行", resources: "窗口管理" },
  event_types: { window: "窗口借还", task: "任务执行与控制", schedule: "任务调度" },
  providers: { ziniao: "紫鸟" },
  levels: { INFO: "信息", WARNING: "警告", ERROR: "错误" },
};

let state = {};

function rebuild() {
  const briefs = details.map(brief);
  state = {
    employees,
    queue: {
      queued: briefs.filter((row) => row.status === "QUEUED").sort((a, b) => a.detail_id - b.detail_id),
      running: briefs.filter((row) => row.status === "RUNNING"),
      recent: briefs.filter((row) => row.last_result)
        .sort((a, b) => b.updated_at - a.updated_at || b.detail_id - a.detail_id).slice(0, 20),
      counts: countsOf(details),
      attention: briefs.filter((row) => ["FAILED", "NEEDS_REVIEW"].includes(row.status))
        .sort((a, b) => b.updated_at - a.updated_at || b.detail_id - a.detail_id).slice(0, 500),
    },
    windows,
    pulls,
    auto: true,
    panel: { browser_label: "紫鸟", can_shutdown: true, token: "mock-token" },
    connection: { mode: "webdriver", company: "YIHANG", username: "yihang子账号-US", port: 9222 },
  };
}

rebuild();

const shops = [
  { id: "27346594397085", name: "YIHANG-US", platform: "亚马逊", account: "yihang子账号-US",
    expired: false, running: true },
  { id: "27346594397086", name: "YIHANG-UK", platform: "亚马逊", account: "yihang子账号-US",
    expired: false, running: false },
  { id: "27346594397087", name: "YIHANG-DE", platform: "亚马逊", account: "yihang子账号-US",
    expired: false, running: true },
  { id: "27346594397088", name: "YIHANG-FR", platform: "亚马逊", account: "yihang子账号-US",
    expired: true, running: false },
];

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function pageLogs(url) {
  const q = (url.searchParams.get("q") || "").toLowerCase();
  const page = Number(url.searchParams.get("page") || 1);
  const size = Number(url.searchParams.get("page_size") || 50);
  const matched = logs.filter((row) =>
    !q || (row.action + " " + row.content).toLowerCase().includes(q));
  return { items: clone(matched.slice((page - 1) * size, page * size)), total: matched.length,
    page, page_size: size, until: NOW, definitions };
}

function action(name, values) {
  if (name === "auto") {
    state.auto = Boolean(values.enabled);
    return { auto: state.auto };
  }
  if (name === "pull") {
    const key = values.employee;
    pulls[key] = { id: NOW, employee_key: key, started_at: NOW, finished_at: NOW + 1,
      status: "SUCCEEDED", reason: "", evidence: "模拟拉取完成（假数据）" };
    rebuild();
    return { pull: { status: "SUCCEEDED", reason: "", evidence: "模拟拉取完成（假数据）" } };
  }
  if (name === "rerun") {
    const row = details.find((item) => item.id === Number(values.id));
    if (!row) throw new Error("明细不存在");
    if (!["FAILED", "NEEDS_REVIEW"].includes(row.status)) throw new Error("只有失败/需人工可以重跑");
    Object.assign(row, { status: "QUEUED", last_result: "", reason: "人工重跑，已放回队尾",
      attempts: 0, window_waits: 0, transient_rounds: 0, updated_at: NOW });
    const max = Math.max(...details.map((item) => item.queue_seq), 0);
    row.queue_seq = max + 1;
    rebuild();
    return {};
  }
  if (name === "inspect_window") {
    const row = windows.find((item) => item.id === Number(values.id));
    if (!row) throw new Error("租约不存在");
    row.status = "CLOSING";
    row.error_message = "";
    return { lease: { ...row }, window_ref: row.window_ref, observed: "窗口已关闭（模拟）",
      windows: [], checked_at: NOW };
  }
  if (name === "save_framework_settings") {
    settings.framework = { ...settings.framework, ...values };
    delete settings.framework.action;
    delete settings.framework.token;
    rebuild();
    return { framework: settings.framework };
  }
  if (name === "save_window_settings") {
    settings.windows.headless = Boolean(values.headless);
    return { windows: settings.windows };
  }
  if (name === "save_tool_settings") {
    settings.tools = { codex_command: values.codex_command || "", codex_args: values.codex_args || "" };
    return { tools: settings.tools };
  }
  if (name === "save_integration") {
    const form = settings.integrations[values.provider];
    if (form) Object.assign(form, values, { app_secret: "", mcp_key: "" });
    return { integration: form || {} };
  }
  if (name === "test_integration") {
    return { integration: { transport: "api", status: 200 } };
  }
  if (name === "detect_webdriver") return { port: 9222 };
  if (name === "verify_connection" || name === "save_connection") return {};
  if (name === "account_overview") {
    return { account: { company: "YIHANG", username: "yihang子账号-US" }, shops: clone(shops),
      fetched_at: NOW, window_error: "" };
  }
  if (name === "shutdown") return {};
  throw new Error(`模拟不支持的操作：${name}`);
}

export async function mockRequest(path, options = {}) {
  const url = new URL(path, "http://mock.local");
  const pathname = url.pathname.replace(/^\/+/, "");
  if (pathname === "state") return clone(state);
  if (pathname === "settings") return clone(settings);
  if (pathname === "session") return clone(state.panel);
  if (pathname === "details") {
    const row = details.find((item) => item.id === Number(url.searchParams.get("id")));
    if (!row) throw new Error("明细不存在");
    const { id, employee_key, business_key, label, sid, shop_id, payload, status, queue_seq,
      attempts, last_result, reason, window_waits, transient_rounds, next_at, created_at,
      updated_at } = row;
    return clone({ detail: { id, employee_key, business_key, label, sid, shop_id, payload,
      status, queue_seq, attempts, last_result, reason, window_waits, transient_rounds,
      next_at, created_at, updated_at }, batches: batchesFor(id) });
  }
  if (pathname === "logs/query") return pageLogs(url);
  if (pathname === "action" && options.method === "POST") {
    const body = JSON.parse(options.body || "{}");
    return action(body.action, body);
  }
  throw new Error(`模拟不支持的接口：${path}`);
}
