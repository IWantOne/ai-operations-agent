let mock = false;

export function useMock(value = true) {
  mock = value;
}

export async function request(path, options) {
  if (mock) return (await import("../dev/mockState.js")).mockRequest(path, options);
  const response = await fetch("/api/" + path, { cache: "no-store", ...options });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || response.statusText);
  return body;
}

export function runAction(action, token, values = {}) {
  return request("action", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, token, ...values }),
  });
}

export function object(value) {
  return typeof value === "string" ? JSON.parse(value || "{}") : value || {};
}

export const shopRoute = (id) => ({ menu: "resources", shop: String(id) });
export const routeHref = (params) => "?" + new URLSearchParams(params);

// 只翻译认得出的简单 cron；其余原样返回，避免编造调度含义。
export function cronLabel(expression) {
  const text = String(expression || "").trim();
  const parts = text.split(/\s+/);
  if (parts.length !== 5) return text || "—";
  const [minute, hour, day, month, weekday] = parts;
  if (day !== "*" || month !== "*" || weekday !== "*") return text;
  if (/^\*\/\d+$/.test(minute) && hour === "*") {
    const step = Number(minute.slice(2));
    return step > 0 ? `每 ${step} 分钟` : text;
  }
  if (minute === "0" && hour === "*") return "每小时";
  if (/^\d+$/.test(minute) && /^\d+$/.test(hour)) {
    const m = Number(minute), h = Number(hour);
    if (m < 60 && h < 24) {
      return `每天 ${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
    }
  }
  return text;
}

export const stamp = (seconds) =>
  seconds == null
    ? "—"
    : new Date(seconds * 1000).toLocaleString("zh-CN", { hour12: false });

// 执行记录和用例时间都要能分清今天/昨天，不能只给时分秒。
export function when(seconds) {
  if (seconds == null) return "—";
  const date = new Date(seconds * 1000);
  const now = new Date();
  const hm = date.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit" });
  if (date.toDateString() === now.toDateString()) return "今天 " + hm;
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) return "昨天 " + hm;
  return date.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" }) + " " + hm;
}

// 明细与批次词表：页面只从这里取中文和颜色，不在组件里另写。
export const states = {
  QUEUED: { label: "待跑", tone: "queued" },
  RUNNING: { label: "运行中", tone: "running" },
  SUCCEEDED: { label: "成功", tone: "succeeded" },
  FAILED: { label: "失败", tone: "failed" },
  NEEDS_REVIEW: { label: "需人工", tone: "review" },
  REQUEUED: { label: "回队尾", tone: "requeued" },
  INTERRUPTED: { label: "中断", tone: "interrupted" },
};

export const stateLabel = (status) => states[status]?.label || status;
export const stateTone = (status) => states[status]?.tone || "queued";

export const windowStates = {
  OPENING: { label: "打开中", tone: "running" },
  ACTIVE: { label: "使用中", tone: "succeeded" },
  CLOSING: { label: "回收中", tone: "review" },
};

export const windowLabel = (status) => windowStates[status]?.label || status;
export const windowTone = (status) => windowStates[status]?.tone || "queued";

// 回队尾不是结果：只有 QUEUED 且带窗口/临时故障计数时才显示“回队尾”。
export const isRequeued = (row) =>
  row.status === "QUEUED" && (Number(row.window_waits) > 0 || Number(row.transient_rounds) > 0);

export function rowState(row) {
  if (!isRequeued(row)) return stateLabel(row.status);
  const count = Number(row.window_waits) || Number(row.transient_rounds);
  return `回队尾：${row.reason || "未给出原因"}（第 ${count} 次）`;
}

export function rowTone(row) {
  return isRequeued(row) ? "requeued" : stateTone(row.status);
}

export const countsFor = (state, employee) =>
  state?.queue?.counts?.[employee] ||
  { QUEUED: 0, RUNNING: 0, SUCCEEDED_TODAY: 0, FAILED: 0, NEEDS_REVIEW: 0 };
