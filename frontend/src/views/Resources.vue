<script setup>
import { computed, inject } from "vue";
import WorkRequests from "../components/WorkRequests.vue";
import AccountOverview from "../components/AccountOverview.vue";
import ShopDetail from "../components/ShopDetail.vue";
import ShopLink from "../components/ShopLink.vue";
import { stamp } from "../api/platform";
const { state, openTask, route, action, busy, navigate } = inject("workbench");
const tabs = { windows: "窗口与队列", shops: "浏览器与账户", diagnostics: "诊断" };
const tab = computed({
  get: () => (Object.hasOwn(tabs, route.value.tab) ? route.value.tab : "windows"),
  set: (value) => navigate({ menu: "resources", tab: value }),
});
const leaseLabels = { OPENING: "打开中", ACTIVE: "使用中", CLOSING: "回收中", CLOSED: "已释放" };
const resourceLabels = { OPENING: "打开中", ACTIVE: "使用中", CLOSING: "回收中", CLOSED: "已释放" };
const activeLeases = computed(() =>
  state.value.leases.filter((l) => ["OPENING", "ACTIVE", "CLOSING"].includes(l.status)));
const leaseByResource = computed(() => {
  const result = new Map();
  for (const lease of activeLeases.value) result.set(lease.resource_id, lease);
  return result;
});
const taskFor = (row) => {
  const taskId = row?.task_id ??
    state.value.executions.find((e) => e.id === row?.execution_id)?.task_id;
  return state.value.tasks.find((t) => t.id === taskId);
};
const employeeName = (key) =>
  state.value.employees?.find((employee) => employee.key === key)?.name || key;
const shopOf = (row) => {
  try {
    return String(JSON.parse(row.run_input || "{}").shop_id || "");
  } catch {
    return "";
  }
};
const waited = (since) => {
  if (!since) return "";
  const seconds = Math.max(0, Date.now() / 1000 - since);
  if (seconds < 60) return `${Math.floor(seconds)} 秒`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟`;
  return `${(seconds / 3600).toFixed(1)} 小时`;
};
const acquireQueue = computed(() =>
  state.value.requests.filter((r) => r.kind === "ziniao.acquire" && r.status === "PENDING"));
const taskQueue = computed(() =>
  state.value.requests.filter((r) => r.kind === "task.run" && r.status === "PENDING"));
const history = computed(() =>
  state.value.leases.filter((l) => !["OPENING", "ACTIVE", "CLOSING"].includes(l.status))
    .slice().sort((a, b) => b.id - a.id).slice(0, 30));
const quota = computed(() => state.value.settings?.queue?.windows ?? "—");
</script>
<template>
  <ShopDetail v-if="route.shop" />
  <template v-else>
    <div class="ap-heading">
      <div><h1>紫鸟资源</h1><p class="ap-muted">只有工作台借出的窗口才计入占用；人工打开的窗口不接管。</p></div>
      <span class="ap-muted">窗口占用 {{ state.resources.length }}/{{ quota }}</span>
    </div>
    <div class="ap-tabs" role="tablist" aria-label="紫鸟资源分区">
      <button v-for="(label, key) in tabs" :key="key" :aria-pressed="tab === key" @click="tab = key">
        {{ label }}
        <span v-if="key === 'windows' && acquireQueue.length" class="ap-count">{{ acquireQueue.length }}</span>
      </button>
    </div>

    <template v-if="tab === 'windows'">
      <h2 class="resource-section-title">当前占用</h2>
      <p v-if="!state.resources.length" class="ap-empty">当前没有工作台借出的窗口。定时任务需要窗口时会在这里登记、排队。</p>
      <section v-for="r in state.resources" :key="r.id" class="ap-panel">
        <div class="ap-panelhead">
          <div>
            <h2><ShopLink :id="String(r.shop_id)" /></h2>
            <p v-if="leaseByResource.get(r.id)">
              {{ employeeName(taskFor(leaseByResource.get(r.id))?.employee_key) }} ·
              {{ taskFor(leaseByResource.get(r.id))?.name || "未知任务" }} ·
              执行 #{{ leaseByResource.get(r.id).execution_id }}
            </p>
            <p v-else>当前无借用</p>
          </div>
          <span :class="['ap-badge', r.status === 'CLOSING' ? 'failed' : 'running']">
            {{ resourceLabels[r.status] || r.status }}
          </span>
        </div>
        <p v-if="leaseByResource.get(r.id)" class="ap-muted">
          申请 #{{ leaseByResource.get(r.id).id }} · 到期 {{ stamp(leaseByResource.get(r.id).expires_at) }}
        </p>
        <p v-if="r.error_message" class="ap-issue" role="alert"><strong>失败原因：</strong>{{ r.error_message }}</p>
        <div v-if="leaseByResource.get(r.id)?.status === 'CLOSING'" class="ap-actions">
          <button class="ap-btn" :disabled="busy" @click="action('inspect_window', leaseByResource.get(r.id).id)">核验是否已关闭</button>
          <button class="ap-btn" :disabled="busy" @click="action('release_window', leaseByResource.get(r.id).id)">尝试关闭并核验</button>
        </div>
        <button v-if="taskFor(leaseByResource.get(r.id))" class="ap-btn"
                @click="openTask(taskFor(leaseByResource.get(r.id)))">查看关联任务</button>
      </section>

      <h2 class="resource-section-title">排队</h2>
      <section class="ap-panel">
        <div class="ap-panelhead"><h2>窗口申请</h2><span class="ap-muted">{{ acquireQueue.length }} 项</span></div>
        <p v-if="!acquireQueue.length" class="ap-muted">没有等待窗口的请求。</p>
        <table v-else class="resource-table">
          <thead><tr><th>店铺</th><th>等待原因</th><th>已等待</th><th>关联执行</th></tr></thead>
          <tbody><tr v-for="r in acquireQueue" :key="r.id">
            <td><ShopLink v-if="shopOf(r)" :id="shopOf(r)" /><span v-else>请求 #{{ r.id }}</span></td>
            <td>{{ r.wait_reason || "等待窗口空闲" }}</td>
            <td>{{ waited(r.created_at) }}</td>
            <td><button v-if="taskFor(r)" class="ap-link" @click="openTask(taskFor(r))">{{ taskFor(r).name }}</button>
              <span v-else>执行 #{{ r.execution_id || "—" }}</span></td>
          </tr></tbody>
        </table>
      </section>
      <section class="ap-panel">
        <div class="ap-panelhead"><h2>任务派发</h2><span class="ap-muted">{{ taskQueue.length }} 项</span></div>
        <p v-if="!taskQueue.length" class="ap-muted">没有排队的任务。</p>
        <table v-else class="resource-table">
          <thead><tr><th>任务</th><th>等待原因</th><th>已等待</th><th>请求</th></tr></thead>
          <tbody><tr v-for="r in taskQueue" :key="r.id">
            <td><button v-if="taskFor(r)" class="ap-link" @click="openTask(taskFor(r))">{{ taskFor(r).name }}</button>
              <span v-else>任务 #{{ r.task_id }}</span></td>
            <td>{{ r.wait_reason || "等待可用名额" }}</td>
            <td>{{ waited(r.created_at) }}</td>
            <td>#{{ r.id }}</td>
          </tr></tbody>
        </table>
      </section>

      <section class="ap-panel">
        <details>
          <summary>最近借还（每个店铺一条）</summary>
          <table v-if="history.length" class="resource-table">
            <thead><tr><th>店铺</th><th>状态</th><th>执行</th><th>申请</th><th>归还时间</th></tr></thead>
            <tbody><tr v-for="l in history" :key="l.id">
              <td><ShopLink :id="String(l.shop_id)" /></td>
              <td>{{ leaseLabels[l.status] || l.status }}
                <div v-if="l.error_message" class="ap-issue">{{ l.error_message }}</div>
              </td>
              <td>{{ l.execution_id ? "#" + l.execution_id : "—" }}</td>
              <td>#{{ l.id }}</td>
              <td>{{ stamp(l.released_at) }}</td>
            </tr></tbody>
          </table>
          <p v-else class="ap-muted">暂无借还记录。</p>
        </details>
      </section>
    </template>

    <AccountOverview v-else-if="tab === 'shops'" />
    <WorkRequests v-else />
  </template>
</template>

<style scoped>
.resource-section-title {margin: 28px 0 16px !important}
.ap-count {color: var(--ap-muted); font-size: 12px; font-weight: 400}
.resource-table {width: 100%; border-collapse: collapse; text-align: left; font-size: 13px}
.resource-table th, .resource-table td {padding: 10px; border-bottom: 1px solid var(--ap-line); vertical-align: top}
.resource-table th {color: var(--ap-muted); font-weight: 500; font-size: 12px}
</style>
