<script setup>
import { computed, inject, ref } from "vue";
import { countsFor, cronLabel, isRequeued, rowState, rowTone, stateLabel, stateTone, when } from "../api/platform";
import DetailDrawer from "../components/DetailDrawer.vue";
const { state, route, navigate, action, busy } = inject("workbench");
const employees = computed(() => state.value.employees || []);
const owner = computed(() => route.value.owner);
const employee = (key) => employees.value.find((entry) => entry.key === key);
const employeeName = (key) => employee(key)?.name || key;
const attention = computed(() => state.value.queue?.attention || []);
const queued = computed(() => (state.value.queue?.queued || []).filter((row) => row.employee === owner.value));
const running = computed(() => (state.value.queue?.running || []).filter((row) => row.employee === owner.value));
const failedRows = computed(() => attention.value.filter((row) => row.employee === owner.value));
const pull = computed(() => state.value.pulls?.[owner.value] || null);
const detailId = ref(null);
const error = ref("");

function counts(key) {
  return countsFor(state.value, key);
}
function open(row) {
  detailId.value = row.detail_id;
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
    </div>
    <p v-if="error" class="ap-issue" role="alert">{{ error }}</p>
    <section class="stage-panel">
      <div class="ap-table-wrap">
        <table class="ap-table">
          <thead><tr><th>业务键</th><th>店铺</th><th>状态与原因</th><th>已跑次数</th><th>窗口等待次数</th><th>临时故障重试</th></tr></thead>
          <tbody>
            <tr v-for="row in attention" :key="row.detail_id" class="clickable" @click="open(row)">
              <td><strong>{{ row.business_key }}</strong><small>明细 #{{ row.detail_id }} · {{ employeeName(row.employee) }}</small></td>
              <td>{{ row.sid || "—" }}</td>
              <td><span :class="['ap-badge', stateTone(row.status)]">{{ stateLabel(row.status) }}</span><small>{{ row.reason || "—" }}</small>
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
      <button v-for="entry in employees" :key="entry.key" class="employee-card"
              @click="navigate({ menu: 'employees', owner: entry.key })">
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
        <span class="ap-link">查看拉取与处理 →</span>
      </button>
    </div>
    <div v-else class="empty">还没有成功加载的员工。先在员工目录补 manifest。</div>
  </template>

  <template v-else>
    <div class="ap-back"><button class="ap-link" @click="navigate({ menu: 'employees' })">← 员工列表</button></div>
    <div class="ap-heading">
      <div><h1>{{ employee(owner).name }}</h1><p>{{ cronLabel(employee(owner).cron) }} · 只显示拉取和处理两个阶段</p></div>
      <span class="ap-muted">{{ counts(owner).QUEUED }} {{ stateLabel("QUEUED") }} · {{ counts(owner).RUNNING }} {{ stateLabel("RUNNING") }} · {{ counts(owner).FAILED }} {{ stateLabel("FAILED") }} · {{ counts(owner).NEEDS_REVIEW }} {{ stateLabel("NEEDS_REVIEW") }}</span>
    </div>
    <p v-if="error" class="ap-issue" role="alert">{{ error }}</p>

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
            <small v-if="pull?.reason">{{ pull.reason }}</small>
            <small v-else-if="pull?.evidence">{{ pull.evidence }}</small>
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
                <td>{{ row.sid || "—" }}</td>
                <td><span :class="['ap-badge', rowTone(row)]">{{ rowState(row) }}</span><small v-if="!isRequeued(row)">{{ row.reason || "—" }}</small></td>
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
                <td>{{ row.sid || "—" }}</td>
                <td><span :class="['ap-badge', rowTone(row)]">{{ rowState(row) }}</span><small v-if="!isRequeued(row)">{{ row.reason || "—" }}</small></td>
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
        <div class="stage-head"><div><h2>处理 · {{ stateLabel("FAILED") }} / {{ stateLabel("NEEDS_REVIEW") }}</h2><p>只有这两类行可以重跑；重跑会新增批次并放回队尾。</p></div><span class="ap-muted">{{ failedRows.length }} 条</span></div>
        <div class="ap-table-wrap">
          <table class="ap-table work-table">
            <thead><tr><th>业务键</th><th>店铺</th><th>状态与原因</th><th>已跑次数</th><th>窗口等待次数</th><th>临时故障重试</th></tr></thead>
            <tbody>
              <tr v-for="row in failedRows" :key="row.detail_id" class="clickable" @click="open(row)">
                <td><strong>{{ row.business_key }}</strong><small>明细 #{{ row.detail_id }}</small></td>
                <td>{{ row.sid || "—" }}</td>
                <td><span :class="['ap-badge', stateTone(row.status)]">{{ stateLabel(row.status) }}</span><small>{{ row.reason || "—" }}</small>
                  <button class="ap-btn" :disabled="busy" @click.stop="rerun(row)">重跑</button></td>
                <td>{{ row.attempts }}</td>
                <td>{{ row.window_waits }}</td>
                <td>{{ row.transient_rounds }}</td>
              </tr>
              <tr v-if="!failedRows.length"><td colspan="6" class="empty">没有失败或需人工的明细。</td></tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  </template>

  <DetailDrawer v-if="detailId" :id="detailId" @close="detailId = null" />
</template>
