<script setup>
import { computed, inject, ref, watch } from "vue";
import { clock, countsFor, cronLabel, isRequeued, outcomeLabel, outcomeTone, outcomes, request, rowState, rowTone, stateLabel, stateTone, when } from "../api/platform";
import DetailDrawer from "../components/DetailDrawer.vue";
import StepProgress from "../components/StepProgress.vue";
const { state, route, navigate, action, busy } = inject("workbench");
const employees = computed(() => state.value.employees || []);
const owner = computed(() => route.value.owner);
const employee = (key) => employees.value.find((entry) => entry.key === key);
const employeeName = (key) => employee(key)?.name || key;
const outcomeFilter = ref("");
const keepOutcome = (row) => !outcomeFilter.value || row.outcome === outcomeFilter.value;
const attention = computed(() => (state.value.queue?.attention || []).filter(keepOutcome));
const queued = computed(() => (state.value.queue?.queued || []).filter((row) => row.employee === owner.value && keepOutcome(row)));
const running = computed(() => (state.value.queue?.running || []).filter((row) => row.employee === owner.value && keepOutcome(row)));
const failedStates = "FAILED,NEEDS_REVIEW";
const PAGE_SIZE = 50;
const failed = ref({ items: [], total: 0, page: 1, page_size: PAGE_SIZE });
const failedPage = ref(1);
const failedError = ref("");
let failedSequence = 0;
const failedKey = computed(() => {
  const row = counts(owner.value);
  return `${row.FAILED}/${row.NEEDS_REVIEW}`;
});
async function loadFailed() {
  const key = owner.value;
  if (!key) return;
  const current = ++failedSequence;
  const params = new URLSearchParams({ employee: key, status: failedStates,
    page: String(failedPage.value), page_size: String(PAGE_SIZE) });
  if (outcomeFilter.value) params.set("outcome", outcomeFilter.value);
  try {
    const result = await request("work?" + params);
    if (current !== failedSequence) return;
    const pages = Math.max(1, Math.ceil((result.total || 0) / PAGE_SIZE));
    if (failedPage.value > pages) {
      failedPage.value = pages;
      return loadFailed();
    }
    failed.value = result;
    failedError.value = "";
  } catch (e) {
    if (current === failedSequence) failedError.value = e.message;
  }
}
watch(() => [owner.value, outcomeFilter.value, failedKey.value], (current, previous) => {
  if (!previous || current[0] !== previous[0]) failed.value = { items: [], total: 0, page: 1, page_size: PAGE_SIZE };
  if (!previous || current[0] !== previous[0] || current[1] !== previous[1]) failedPage.value = 1;
  loadFailed();
}, { immediate: true });
function goPage(delta) {
  const pages = Math.max(1, Math.ceil((failed.value.total || 0) / PAGE_SIZE));
  const next = failedPage.value + delta;
  if (next < 1 || next > pages) return;
  failedPage.value = next;
  loadFailed();
}
const pull = computed(() => state.value.pulls?.[owner.value] || null);
const paused = computed(() => state.value.paused?.[owner.value] || null);
const detailId = ref(null);
const error = ref("");

function counts(key) {
  return countsFor(state.value, key);
}
function employeeAuto(key) {
  return Boolean(state.value.employee_auto?.[key]);
}
function shopName(row) {
  return row.shop_name || row.sid || "—";
}
function stepsFor(row) {
  return employee(row.employee)?.steps || [];
}
function stepLabel(row, key) {
  return stepsFor(row).find((step) => step.key === key)?.label || key || "—";
}
function runMinutes(startedAt) {
  if (!startedAt) return 0;
  return Math.max(0, Math.floor((Date.now() / 1000 - startedAt) / 60));
}
function attemptLabel(row) {
  return `第 ${Math.min((Number(row.auto_retries) || 0) + 1, 8)}/8 次`;
}
function open(row) {
  detailId.value = row.detail_id;
}
async function toggleAuto(key) {
  error.value = "";
  try {
    await action("employee_auto", { employee: key, enabled: !employeeAuto(key) });
  } catch (e) {
    error.value = e.message;
  }
}
async function resume() {
  error.value = "";
  try {
    await action("resume", { employee: owner.value });
  } catch (e) {
    error.value = e.message;
  }
}
async function runPull() {
  error.value = "";
  try {
    await action("pull", { employee: owner.value });
  } catch (e) {
    error.value = e.message;
  }
}
async function rerun(row) {
  error.value = "";
  try {
    await action("rerun", { id: row.detail_id });
  } catch (e) {
    error.value = e.message;
  }
}
</script>
<template>
  <template v-if="route.attention">
    <div class="ap-back"><button class="ap-link" @click="navigate({ menu: 'overview' })">← 返回总览</button></div>
    <div class="ap-heading">
      <div><h1>{{ stateLabel("FAILED") }} + {{ stateLabel("NEEDS_REVIEW") }}</h1><p>共 {{ attention.length }} 条；点击一行看全部批次，失败/需人工可直接重跑。</p></div>
      <div class="employee-head-actions">
        <label class="ap-muted">结果筛选
          <select v-model="outcomeFilter">
            <option value="">全部结果</option>
            <option v-for="(item, key) in outcomes" :key="key" :value="key">{{ item.label }}</option>
          </select>
        </label>
      </div>
    </div>
    <p v-if="error" class="ap-issue" role="alert">{{ error }}</p>
    <section class="stage-panel">
      <div class="ap-table-wrap">
        <table class="ap-table">
          <thead><tr><th>业务键</th><th>店铺</th><th>状态与原因</th><th>已跑次数</th><th>窗口等待次数</th><th>临时故障重试</th></tr></thead>
          <tbody>
            <tr v-for="row in attention" :key="row.detail_id" class="clickable" @click="open(row)">
              <td><strong>{{ row.business_key }}</strong><small>明细 #{{ row.detail_id }} · {{ employeeName(row.employee) }}</small></td>
              <td :title="row.sid || ''">{{ shopName(row) }}</td>
              <td><span :class="['ap-badge', stateTone(row.status)]">{{ stateLabel(row.status) }}</span><span v-if="row.outcome" :class="['ap-badge', outcomeTone(row.outcome)]">{{ outcomeLabel(row.outcome) }}</span><small>{{ row.reason || "—" }}</small>
                <button class="ap-btn" :disabled="busy" @click.stop="rerun(row)">重跑</button></td>
              <td>{{ row.attempts }}</td>
              <td>{{ row.window_waits }}</td>
              <td>{{ row.transient_rounds }}</td>
            </tr>
            <tr v-if="!attention.length"><td colspan="6" class="empty">当前没有失败或需人工的明细。</td></tr>
          </tbody>
        </table>
      </div>
    </section>
  </template>

  <template v-else-if="!owner || !employee(owner)">
    <div class="ap-heading">
      <div><h1>员工</h1><p>选一个员工，只看拉取和处理两个阶段。</p></div>
      <span class="ap-muted">{{ employees.length }} 位员工</span>
    </div>
    <div v-if="employees.length" class="employee-grid">
      <div v-for="entry in employees" :key="entry.key" class="employee-card" role="button"
           tabindex="0" @click="navigate({ menu: 'employees', owner: entry.key })"
           @keydown.enter="navigate({ menu: 'employees', owner: entry.key })">
        <div>
          <h2>{{ entry.name }}</h2>
          <p class="ap-muted">{{ cronLabel(entry.cron) }} · {{ entry.needs_window ? "需要紫鸟窗口" : "不需要窗口" }}</p>
        </div>
        <div class="employee-counts">
          <div><b>{{ counts(entry.key).QUEUED }}</b><span>{{ stateLabel("QUEUED") }}</span></div>
          <div><b>{{ counts(entry.key).RUNNING }}</b><span>{{ stateLabel("RUNNING") }}</span></div>
          <div><b>{{ counts(entry.key).SUCCEEDED_TODAY }}</b><span>今日{{ stateLabel("SUCCEEDED") }}</span></div>
          <div><b>{{ counts(entry.key).FAILED }}</b><span>{{ stateLabel("FAILED") }}</span></div>
          <div><b>{{ counts(entry.key).NEEDS_REVIEW }}</b><span>{{ stateLabel("NEEDS_REVIEW") }}</span></div>
        </div>
        <div class="employee-card-foot">
          <span class="ap-link">查看拉取与处理 →</span>
          <button class="ap-btn" :disabled="busy" @click.stop="toggleAuto(entry.key)">
            自动：{{ employeeAuto(entry.key) ? "开" : "停" }}
          </button>
        </div>
      </div>
    </div>
    <div v-else class="empty">还没有成功加载的员工。先在员工目录补 manifest。</div>
  </template>

  <template v-else>
    <div class="ap-back"><button class="ap-link" @click="navigate({ menu: 'employees' })">← 员工列表</button></div>
    <div class="ap-heading">
      <div><h1>{{ employee(owner).name }}</h1><p>{{ cronLabel(employee(owner).cron) }} · 只显示拉取和处理两个阶段</p></div>
      <div class="employee-head-actions">
        <label class="ap-muted">结果
          <select v-model="outcomeFilter">
            <option value="">全部结果</option>
            <option v-for="(item, key) in outcomes" :key="key" :value="key">{{ item.label }}</option>
          </select>
        </label>
        <span class="ap-muted">{{ counts(owner).QUEUED }} {{ stateLabel("QUEUED") }} · {{ counts(owner).RUNNING }} {{ stateLabel("RUNNING") }} · {{ counts(owner).FAILED }} {{ stateLabel("FAILED") }} · {{ counts(owner).NEEDS_REVIEW }} {{ stateLabel("NEEDS_REVIEW") }}</span>
        <button class="ap-btn" :disabled="busy" @click="toggleAuto(owner)">
          自动：{{ employeeAuto(owner) ? "开" : "停" }}
        </button>
      </div>
    </div>
    <p v-if="error" class="ap-issue" role="alert">{{ error }}</p>

    <section v-if="paused" class="pause-row" aria-label="员工暂停提示">
      <span class="ap-badge failed">已暂停</span>
      <strong>{{ employee(owner).name }}已暂停：{{ paused.reason }}（since {{ clock(paused.since) }}）</strong>
      <button class="ap-btn" :disabled="busy" @click="resume">恢复</button>
    </section>

    <div class="stage-grid">
      <section class="stage-panel">
        <div class="stage-head">
          <div><h2>拉取</h2><p>定时同步来源，通知完立即结束；不等待明细。</p></div>
          <button class="ap-btn" :disabled="busy" @click="runPull">运行一次</button>
        </div>
        <dl class="pull-facts">
          <div><dt>定时</dt><dd>{{ cronLabel(employee(owner).cron) }}</dd></div>
          <div><dt>上次结果</dt><dd>
            <span v-if="pull" :class="['ap-badge', stateTone(pull.status)]">{{ stateLabel(pull.status) }}</span>
            <span v-else class="ap-muted">尚未拉取</span>
            <small v-if="pull">{{ when(pull.finished_at || pull.started_at) }}</small>
            <small v-if="pull?.evidence">{{ pull.evidence }}</small>
            <small v-if="pull?.reason">{{ pull.reason }}</small>
          </dd></div>
          <div><dt>最近拉取</dt><dd>{{ pull ? when(pull.started_at) : "—" }}</dd></div>
        </dl>
      </section>

      <section class="stage-panel">
        <div class="stage-head"><div><h2>处理 · 待跑队列</h2><p>按顺序等窗口/名额；回队尾不显示成失败。</p></div><span class="ap-muted">{{ queued.length }} 条</span></div>
        <div class="ap-table-wrap">
          <table class="ap-table work-table">
            <thead><tr><th>业务键</th><th>店铺</th><th>状态与原因</th><th>已跑次数</th><th>窗口等待次数</th><th>临时故障重试</th></tr></thead>
            <tbody>
              <tr v-for="row in queued" :key="row.detail_id" class="clickable" @click="open(row)">
                <td><strong>{{ row.business_key }}</strong><small>明细 #{{ row.detail_id }}</small></td>
                <td :title="row.sid || ''">{{ shopName(row) }}</td>
                <td><span :class="['ap-badge', rowTone(row)]">{{ rowState(row) }}</span><span v-if="row.outcome" :class="['ap-badge', outcomeTone(row.outcome)]">{{ outcomeLabel(row.outcome) }}</span><small v-if="!isRequeued(row)">{{ row.reason || "—" }}</small></td>
                <td>{{ row.attempts }}</td>
                <td>{{ row.window_waits }}</td>
                <td>{{ row.transient_rounds }}</td>
              </tr>
              <tr v-if="!queued.length"><td colspan="6" class="empty">待跑队列为空。</td></tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="stage-panel">
        <div class="stage-head"><div><h2>处理 · 运行名单</h2><p>同店铺同时只跑一条。</p></div><span class="ap-muted">{{ running.length }} 条</span></div>
        <div class="ap-table-wrap">
          <table class="ap-table work-table">
            <thead><tr><th>业务键</th><th>店铺</th><th>状态与原因</th><th>已跑次数</th><th>窗口等待次数</th><th>临时故障重试</th></tr></thead>
            <tbody>
              <tr v-for="row in running" :key="row.detail_id" class="clickable" @click="open(row)">
                <td><strong>{{ row.business_key }}</strong><small>明细 #{{ row.detail_id }}</small></td>
                <td :title="row.sid || ''">{{ shopName(row) }}</td>
                <td><span :class="['ap-badge', rowTone(row)]">{{ rowState(row) }}</span><span v-if="row.outcome" :class="['ap-badge', outcomeTone(row.outcome)]">{{ outcomeLabel(row.outcome) }}</span><small v-if="!isRequeued(row)">{{ row.reason || "—" }}</small>
                  <div class="run-meta">{{ attemptLabel(row) }} · 已运行 {{ runMinutes(row.run_started_at) }} 分钟</div>
                  <StepProgress :steps="stepsFor(row)" :done="row.steps_done"
                                :current="row.step" :current-started-at="row.step_started_at"
                                :finished-at="row.finished_at" :running="row.status === 'RUNNING'" />
                </td>
                <td>{{ row.attempts }}</td>
                <td>{{ row.window_waits }}</td>
                <td>{{ row.transient_rounds }}</td>
              </tr>
              <tr v-if="!running.length"><td colspan="6" class="empty">运行名单为空。</td></tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="stage-panel">
        <div class="stage-head"><div><h2>处理 · {{ stateLabel("FAILED") }} / {{ stateLabel("NEEDS_REVIEW") }}</h2><p>只有这两类行可以重跑；重跑会新增批次并放回队尾。</p></div><span class="ap-muted">{{ failed.total }} 条</span></div>
        <p v-if="failedError" class="ap-issue" role="alert">读取失败/需人工明细失败：{{ failedError }}</p>
        <div class="ap-table-wrap">
          <table class="ap-table work-table">
            <thead><tr><th>业务键</th><th>店铺</th><th>状态与原因</th><th>已跑次数</th><th>窗口等待次数</th><th>临时故障重试</th></tr></thead>
            <tbody>
              <tr v-for="row in failed.items" :key="row.detail_id" class="clickable" @click="open(row)">
                <td><strong>{{ row.business_key }}</strong><small>明细 #{{ row.detail_id }}</small></td>
                <td :title="row.sid || ''">{{ shopName(row) }}</td>
                <td><span :class="['ap-badge', stateTone(row.status)]">{{ stateLabel(row.status) }}</span><small>{{ row.reason || "—" }}</small>
                  <div v-if="row.step" class="run-meta">卡在：{{ stepLabel(row, row.step) }}</div>
                  <StepProgress :steps="stepsFor(row)" :done="row.steps_done"
                                :current="row.step" :current-started-at="row.step_started_at"
                                :finished-at="row.finished_at" :running="row.status === 'RUNNING'" failed />
                  <button class="ap-btn" :disabled="busy" @click.stop="rerun(row)">重跑</button></td>
                <td>{{ row.attempts }}</td>
                <td>{{ row.window_waits }}</td>
                <td>{{ row.transient_rounds }}</td>
              </tr>
              <tr v-if="!failed.items.length"><td colspan="6" class="empty">没有失败或需人工的明细。</td></tr>
            </tbody>
          </table>
        </div>
        <div v-if="failed.total > PAGE_SIZE" class="pager">
          <button class="ap-btn" :disabled="failedPage <= 1" @click="goPage(-1)">上一页</button>
          <span class="ap-muted">第 {{ failedPage }} / {{ Math.ceil(failed.total / PAGE_SIZE) }} 页</span>
          <button class="ap-btn" :disabled="failedPage >= Math.ceil(failed.total / PAGE_SIZE)" @click="goPage(1)">下一页</button>
        </div>
      </section>
    </div>
  </template>

  <DetailDrawer v-if="detailId" :id="detailId" @close="detailId = null" />
</template>
<style scoped>
.pause-row {display:flex;align-items:center;gap:12px;margin: 0 0 16px;padding:12px 16px;
  border:1px solid var(--ap-red);border-radius:8px;
  background:color-mix(in srgb, var(--ap-red) 7%, var(--ap-panel))}
.pause-row strong {flex:1;font-size:14px}
.employee-card {cursor:pointer;text-align:left}
.employee-card-foot {display:flex;align-items:center;justify-content:space-between;gap:12px}
.employee-head-actions {display:flex;align-items:center;gap:12px;flex-wrap:wrap;justify-content:flex-end}
.run-meta {margin-top:6px;color:var(--ap-muted);font-size:12px}
.pager {display:flex;align-items:center;justify-content:flex-end;gap:10px;padding:10px 16px;
  border-top:1px solid var(--ap-line)}
</style>
