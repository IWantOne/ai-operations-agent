<script setup>
import { computed, onMounted, onUnmounted, provide, ref } from "vue";
import Overview from "./views/Overview.vue";
import Employees from "./views/Employees.vue";
import Resources from "./views/Resources.vue";
import Settings from "./views/Settings.vue";
import Logs from "./views/Logs.vue";
import { request, runAction, useMock } from "./api/platform";

const mock = new URLSearchParams(location.search).get("mock") === "1";
if (mock) useMock(true);

const menus = {
  overview: ["总览", Overview],
  employees: ["员工", Employees],
  resources: ["紫鸟窗口", Resources],
  logs: ["日志", Logs],
  config: ["配置", Settings],
};
const navIcons = {
  overview: "M3 3h8v8H3z M15 3h6v5h-6z M3 15h8v6H3z M15 12h6v9h-6z",
  employees: "M16 20H2v-2c0-6 14-6 14 0z M13 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M17 4a4 4 0 0 1 0 7 M18 14q4 0 4 5",
  resources: "M2 4h20v14H2z M8 22h8 M12 18v4 M2 8h20",
  logs: "M5 3h14v18H5z M8 7h8 M8 12h8 M8 17h5",
  config: "M3 5h8m4 0h6 M3 12h2m4 0h12 M3 19h11m4 0h3 M11 2v6 M5 9v6 M14 16v6",
};
const readRoute = () => Object.fromEntries(new URLSearchParams(location.search));
const route = ref(readRoute());
const menu = computed(() =>
  Object.hasOwn(menus, route.value.menu) ? route.value.menu : (route.value.owner ? "employees" : "overview"),
);
const state = ref(null),
  error = ref(""),
  notice = ref(""),
  busy = ref(false),
  updated = ref("");
const accountOverview = ref(null), accountLoading = ref(false), accountError = ref("");
let accountRequest, accountVersion = 0;
function loadAccounts(force = false) {
  if (accountRequest) return accountRequest;
  if (accountOverview.value && !force) return Promise.resolve(accountOverview.value);
  accountLoading.value = true;
  accountError.value = "";
  const version = ++accountVersion;
  accountRequest = request("action", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "account_overview", token: state.value?.panel?.token }),
  }).then(result => {
    if (version === accountVersion) accountOverview.value = result;
    return result;
  }).catch(e => {
    if (version === accountVersion) accountError.value = e.message;
  }).finally(() => {
    if (version === accountVersion) { accountLoading.value = false; accountRequest = null; }
  });
  return accountRequest;
}
let sequence = 0,
  timer,
  stopped = false;
function query(params) {
  const values = mock ? { ...params, mock: "1" } : params;
  return "?" + new URLSearchParams(values);
}
function navigate(params) {
  const next = query(params);
  if (location.search === next) return;
  history.pushState(null, "", next);
  route.value = readRoute();
}
function back() {
  route.value = readRoute();
}
async function refresh() {
  const current = ++sequence;
  try {
    const data = await request("state");
    if (current !== sequence || stopped) return;
    state.value = data;
    updated.value = new Date().toLocaleTimeString("zh-CN");
    error.value = "";
  } catch (e) {
    if (current === sequence && !stopped) error.value = "读取平台状态失败：" + e.message;
  }
}
async function action(name, values = {}) {
  if (busy.value || stopped) return null;
  busy.value = true;
  try {
    const result = await runAction(name, state.value?.panel?.token, values);
    if (name === "shutdown") {
      notice.value = "服务正在收尾，队列已保留。可继续查看日志和执行进度。";
      return result;
    }
    notice.value = "操作已提交";
    await refresh();
    return result;
  } catch (e) {
    notice.value = e.message;
    throw e;
  } finally {
    busy.value = false;
  }
}
async function poll() {
  await refresh();
  if (!stopped) timer = setTimeout(poll, 2000);
}
onMounted(() => {
  poll();
  addEventListener("popstate", back);
});
onUnmounted(() => {
  stopped = true;
  clearTimeout(timer);
  removeEventListener("popstate", back);
});
provide("workbench", { state, route, navigate, action, busy, refresh,
  accountOverview, accountLoading, accountError, loadAccounts });
</script>
<template>
  <div id="agent-console-demo" aria-label="员工工作台">
    <header class="ap-header shell-nav">
      <strong class="brand"><svg viewBox="0 0 32 32" width="32" height="32" aria-hidden="true"><rect width="32" height="32" rx="8" fill="#9ce4c8"/><path d="M6 22 13 9h5l-7 13zm10 0 5-9 5 9z" fill="#143e37"/></svg> Agent 工作台</strong>
      <nav aria-label="主导航">
        <button
          v-for="([label], key) in menus"
          :key="key"
          :aria-current="menu === key ? 'page' : undefined"
          @click="navigate({ menu: key })"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="navIcons[key]" /></svg>
          {{ label }}
        </button>
      </nav>
      <span v-if="state?.connection" class="ap-demo">WebDriver · 本机端口 {{ state.connection.port }}</span>
      <span v-else-if="state" class="ap-demo">WebDriver · 未配置</span>
    </header>
    <main class="ap-main">
      <p v-if="error" class="sync-error" role="alert">{{ error }} {{ state ? "当前显示上次同步的数据。" : "" }}
        <button class="ap-btn" @click="refresh">重新读取</button>
      </p>
      <component :is="menus[menu][1]" v-if="state || menu === 'logs'" />
      <p v-else-if="!error">正在读取工作台…</p>
    </main>
    <div v-if="notice" class="ap-notice" role="status" @click="notice = ''">
      {{ notice }}
    </div>
    <footer>
      <time>最近同步 {{ updated || "—" }}</time>
      <button
        v-if="menu === 'config' && state?.panel?.can_shutdown"
        class="ap-btn"
        :disabled="busy"
        @click="action('shutdown').catch(() => {})"
      >
        停止服务
      </button>
    </footer>
  </div>
</template>
<style>
:root {
  color-scheme: light dark;
}
body {
  margin: 0;
  padding: 0;
  background: Canvas;
}
#agent-console-demo :is(button, summary) {
  cursor: pointer;
}
#agent-console-demo footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
#agent-console-demo a {
  color: var(--ap-accent);
}
#agent-console-demo .ap-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.7;
  white-space: nowrap;
  background: var(--ap-soft);
  color: var(--ap-muted);
}
#agent-console-demo .ap-badge.queued { background: var(--ap-soft); color: var(--ap-muted); }
#agent-console-demo .ap-badge.running { background: var(--ap-bluebg); color: var(--ap-blue); }
#agent-console-demo .ap-badge.succeeded { background: var(--ap-soft); color: var(--ap-accent); }
#agent-console-demo .ap-badge.failed { background: var(--ap-redbg); color: var(--ap-red); }
#agent-console-demo .ap-badge.review { background: var(--ap-warnbg); color: var(--ap-warn); }
#agent-console-demo .ap-badge.requeued { background: var(--ap-soft); color: var(--ap-muted); }
#agent-console-demo .ap-badge.interrupted { background: var(--ap-soft); color: var(--ap-muted); }
#agent-console-demo .ap-big {
  display: flex;
  align-items: baseline;
  gap: 15px;
  width: 100%;
  padding: 26px 30px;
  border: 1px solid var(--ap-line);
  border-radius: 12px;
  background: var(--ap-panel);
  color: var(--ap-text);
  text-align: left;
}
#agent-console-demo .ap-big:hover { border-color: var(--ap-red); }
#agent-console-demo .ap-big strong { font-size: 58px; line-height: 1; color: var(--ap-red); font-variant-numeric: tabular-nums; }
#agent-console-demo .ap-big span { font-size: 16px; color: var(--ap-muted); }
#agent-console-demo .ap-big small { margin-left: auto; color: var(--ap-muted); font-size: 12px; }
#agent-console-demo .ap-table { width: 100%; border-collapse: collapse; text-align: left; font-size: 13px; }
#agent-console-demo .ap-table th { color: var(--ap-muted); font-weight: 500; font-size: 12px; padding: 10px 12px; border-bottom: 1px solid var(--ap-line); white-space: nowrap; }
#agent-console-demo .ap-table td { padding: 11px 12px; border-bottom: 1px solid var(--ap-line); vertical-align: top; }
#agent-console-demo .ap-table tbody tr:hover { background: var(--ap-bg); }
#agent-console-demo .ap-table tbody tr.clickable { cursor: pointer; }
#agent-console-demo .ap-table small { display: block; color: var(--ap-muted); margin-top: 4px; overflow-wrap: anywhere; }
#agent-console-demo .ap-table .ap-badge { white-space: normal; }
#agent-console-demo .ap-table th:last-child, #agent-console-demo .ap-table td:last-child { width: 1%; white-space: nowrap; }
#agent-console-demo .ap-table.work-table { table-layout: fixed; }
#agent-console-demo .ap-table.work-table th:last-child { white-space: normal; }
#agent-console-demo .ap-table.work-table th:nth-child(1) { width: 18%; }
#agent-console-demo .ap-table.work-table th:nth-child(2) { width: 9%; }
#agent-console-demo .ap-table.work-table th:nth-child(3) { width: 33%; }
#agent-console-demo .ap-table.work-table th:nth-child(4) { width: 10%; }
#agent-console-demo .ap-table.work-table th:nth-child(5) { width: 15%; }
#agent-console-demo .ap-table.work-table th:nth-child(6) { width: 15%; }
#agent-console-demo .ap-table.lease-table { table-layout: fixed; }
#agent-console-demo .ap-table.lease-table th:nth-child(1) { width: 19%; }
#agent-console-demo .ap-table.lease-table th:nth-child(2) { width: 12%; }
#agent-console-demo .ap-table.lease-table th:nth-child(3) { width: 20%; }
#agent-console-demo .ap-table.lease-table th:nth-child(4) { width: 27%; }
#agent-console-demo .ap-table.lease-table th:nth-child(5) { width: 10%; }
#agent-console-demo .ap-table.lease-table th:nth-child(6) { width: 12%; }
#agent-console-demo .ap-table.foreign-table { table-layout: fixed; }
#agent-console-demo .ap-table.foreign-table th:nth-child(1) { width: 18%; }
#agent-console-demo .ap-table.foreign-table th:nth-child(2) { width: 28%; }
#agent-console-demo .ap-table.foreign-table th:nth-child(3) { width: 28%; }
#agent-console-demo .ap-table.foreign-table th:nth-child(4) { width: 26%; }
#agent-console-demo .ap-table-wrap { overflow-x: auto; }
#agent-console-demo .empty { padding: 26px 18px; color: var(--ap-muted); text-align: center; font-size: 13px; }
#agent-console-demo .stage-grid { display: grid; gap: 18px; }
#agent-console-demo .stage-panel { background: var(--ap-panel); border: 1px solid var(--ap-line); border-radius: 10px; overflow: clip; }
#agent-console-demo .stage-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 17px 20px; border-bottom: 1px solid var(--ap-line); }
#agent-console-demo .stage-head h2 { font-size: 16px; }
#agent-console-demo .stage-head p { color: var(--ap-muted); font-size: 12px; margin-top: 4px; }
#agent-console-demo .pull-facts { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; padding: 18px 20px; }
#agent-console-demo .pull-facts dt { color: var(--ap-muted); font-size: 12px; margin-bottom: 4px; }
#agent-console-demo .pull-facts dd { margin: 0; overflow-wrap: anywhere; }
#agent-console-demo .pull-facts small { display: block; color: var(--ap-muted); margin-top: 4px; }
#agent-console-demo .employee-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(265px, 1fr)); gap: 16px; }
#agent-console-demo .employee-card { display: flex; flex-direction: column; gap: 14px; padding: 20px; background: var(--ap-panel); border: 1px solid var(--ap-line); border-radius: 10px; text-align: left; color: var(--ap-text); }
#agent-console-demo .employee-card:hover { border-color: var(--ap-accent); }
#agent-console-demo .employee-card h2 { font-size: 17px; }
#agent-console-demo .employee-counts { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 6px; }
#agent-console-demo .employee-counts b { display: block; font-size: 19px; font-variant-numeric: tabular-nums; }
#agent-console-demo .employee-counts span { display: block; color: var(--ap-muted); font-size: 11px; }
#agent-console-demo .employee-pull { border-top: 1px solid var(--ap-line); padding-top: 11px; color: var(--ap-muted); font-size: 12px; }
#agent-console-demo .employee-pull strong { color: var(--ap-text); font-weight: 600; }
#agent-console-demo .auto-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
#agent-console-demo .auto-row .ap-badge { font-size: 13px; }
#agent-console-demo .drawer-backdrop { position: fixed; inset: 0; z-index: 40; background: rgb(0 0 0 / 34%); display: flex; justify-content: flex-end; }
#agent-console-demo .detail-drawer { width: min(760px, 94vw); height: 100%; overflow: auto; background: var(--ap-panel); box-shadow: -12px 0 32px rgb(0 0 0 / 18%); padding: 24px; }
#agent-console-demo .drawer-head { display: flex; justify-content: space-between; align-items: start; gap: 14px; margin-bottom: 18px; }
#agent-console-demo .drawer-head h2 { overflow-wrap: anywhere; }
#agent-console-demo .drawer-meta { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 20px; padding: 16px 0; border-top: 1px solid var(--ap-line); border-bottom: 1px solid var(--ap-line); }
#agent-console-demo .drawer-meta dt { color: var(--ap-muted); font-size: 12px; margin-bottom: 4px; }
#agent-console-demo .drawer-meta dd { margin: 0; overflow-wrap: anywhere; }
#agent-console-demo .drawer pre { max-height: 260px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; background: var(--ap-bg); border: 1px solid var(--ap-line); border-radius: 6px; padding: 10px; }
#agent-console-demo .drawer-section { margin-top: 20px; }
#agent-console-demo .drawer-section h3 { margin-bottom: 10px; }
#agent-console-demo .framework-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 16px; }
#agent-console-demo .framework-grid label { display: grid; gap: 7px; font-size: 13px; }
#agent-console-demo .framework-grid input { width: 100%; font: inherit; padding: 9px; border-radius: 6px; border: 1px solid var(--ap-line); background: var(--ap-bg); color: var(--ap-text); }
#agent-console-demo .form-actions { display: flex; gap: 12px; align-items: center; margin-top: 18px; flex-wrap: wrap; }
#agent-console-demo .form-message { margin-top: 10px; font-size: 13px; }
#agent-console-demo .form-message.error { color: var(--ap-red); }
#agent-console-demo .filters { display: flex; gap: 12px; align-items: end; flex-wrap: wrap; margin: 14px 0; }
#agent-console-demo .filters label { display: grid; gap: 6px; font-size: 12px; color: var(--ap-muted); }
#agent-console-demo .filters input, #agent-console-demo .filters select { font: inherit; padding: 8px; border-radius: 6px; border: 1px solid var(--ap-line); background: var(--ap-panel); color: var(--ap-text); }
@media (max-width: 760px) {
  #agent-console-demo .employee-counts { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  #agent-console-demo .pull-facts { grid-template-columns: 1fr; }
}
</style>
