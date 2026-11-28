<script setup>
import { computed, inject, ref, watch } from "vue";
import { outcomes, outcomeLabel, outcomeTone, request, stateLabel, stateTone, stamp } from "../api/platform";
import StepProgress from "./StepProgress.vue";
const props = defineProps({ id: { type: Number, required: true } });
const emit = defineEmits(["close"]);
const { state } = inject("workbench");
const detail = ref(null), batches = ref([]), error = ref(""), loading = ref(false);
const outcomeFilter = ref("");
const visibleBatches = computed(() =>
  outcomeFilter.value ? batches.value.filter((run) => run.outcome === outcomeFilter.value) : batches.value);
const employeeName = computed(() => {
  const key = detail.value?.employee_key;
  return state.value?.employees?.find((entry) => entry.key === key)?.name || key || "—";
});
const steps = computed(() => state.value?.employees?.find(
  (entry) => entry.key === detail.value?.employee_key)?.steps || []);
const latest = computed(() => batches.value[batches.value.length - 1] || null);
const started = computed(() => {
  const map = new Map();
  for (const run of batches.value) {
    for (const item of stepsOf(run)) map.set(item.key, item.started_at);
  }
  return map;
});
function stepsOf(run) {
  if (!run) return [];
  let value = run.steps_done;
  if (typeof value === "string") {
    try { value = JSON.parse(value || "[]"); } catch { value = []; }
  }
  return Array.isArray(value) ? value : [];
}
function stepLabel(key) {
  return steps.value.find((step) => step.key === key)?.label || key || "—";
}
const payloadText = computed(() => detail.value ? JSON.stringify(detail.value.payload || {}, null, 2) : "");
async function load() {
  loading.value = true;
  error.value = "";
  try {
    const data = await request("details?id=" + props.id);
    detail.value = data.detail;
    batches.value = data.batches || [];
  } catch (e) {
    error.value = e.message;
  } finally {
    loading.value = false;
  }
}
watch(() => props.id, load, { immediate: true });
</script>
<template>
  <div class="drawer-backdrop" @click.self="emit('close')">
    <aside class="detail-drawer" role="dialog" aria-modal="true" aria-label="明细详情">
      <div class="drawer-head">
        <div>
          <h2>{{ detail?.label || detail?.business_key || "明细 #" + id }}</h2>
          <p class="ap-muted">{{ employeeName }} · 明细 #{{ id }}</p>
        </div>
        <button class="ap-btn" @click="emit('close')">关闭</button>
      </div>
      <p v-if="loading" class="ap-muted">正在读取明细…</p>
      <p v-else-if="error" class="ap-issue" role="alert">{{ error }}</p>
      <template v-else-if="detail">
        <dl class="drawer-meta">
          <div><dt>业务键</dt><dd>{{ detail.business_key }}</dd></div>
          <div><dt>店铺</dt><dd :title="detail.sid || ''">{{ detail.shop_name || detail.sid || "—" }}</dd></div>
          <div><dt>当前状态</dt><dd><span :class="['ap-badge', stateTone(detail.status)]">{{ stateLabel(detail.status) }}</span></dd></div>
          <div><dt>最近结果</dt><dd>{{ detail.last_result ? stateLabel(detail.last_result) : "尚未产出结果" }}</dd></div>
          <div><dt>结果类型</dt><dd>
            <span v-if="detail.outcome" :class="['ap-badge', outcomeTone(detail.outcome)]">{{ outcomeLabel(detail.outcome) }}</span>
            <span v-else class="ap-muted">—</span>
          </dd></div>
          <div><dt>原因</dt><dd>{{ detail.reason || "—" }}</dd></div>
          <div><dt>已跑次数</dt><dd>{{ detail.attempts }}</dd></div>
          <div><dt>窗口等待次数</dt><dd>{{ detail.window_waits }}</dd></div>
          <div><dt>临时故障重试</dt><dd>{{ detail.transient_rounds }}</dd></div>
          <div><dt>队内顺序</dt><dd>{{ detail.queue_seq }}</dd></div>
          <div><dt>更新时间</dt><dd>{{ stamp(detail.updated_at) }}</dd></div>
        </dl>
        <section v-if="steps.length" class="drawer-section">
          <h3>当前步骤</h3>
          <StepProgress :steps="steps" :done="latest?.steps_done" :current="latest?.step"
                        :current-started-at="latest?.step_started_at"
                        :finished-at="latest?.finished_at"
                        :running="latest?.status === 'RUNNING'"
                        :failed="detail.status === 'FAILED'" />
          <p v-if="detail.status === 'FAILED' && latest?.step" class="ap-muted">
            卡在：{{ stepLabel(latest.step) }}
          </p>
          <ul class="step-times">
            <li v-for="step in steps" :key="step.key">
              <span>{{ step.label }}</span>
              <time>{{ started.get(step.key) ? stamp(started.get(step.key)) : "—" }}</time>
            </li>
          </ul>
        </section>
        <section class="drawer-section">
          <h3>payload</h3>
          <pre>{{ payloadText }}</pre>
        </section>
        <section class="drawer-section">
          <h3>全部批次（{{ batches.length }}）</h3>
          <label class="ap-muted">结果筛选
            <select v-model="outcomeFilter">
              <option value="">全部结果</option>
              <option v-for="(item, key) in outcomes" :key="key" :value="key">{{ item.label }}</option>
            </select>
          </label>
          <div class="ap-table-wrap">
            <table class="ap-table">
              <thead><tr><th>批次</th><th>开始</th><th>结束</th><th>状态</th><th>结果</th><th>卡在</th><th>原因</th><th>证据 / 确认点</th></tr></thead>
              <tbody>
                <tr v-for="run in visibleBatches" :key="run.id">
                  <td>#{{ run.id }}</td>
                  <td>{{ stamp(run.started_at) }}</td>
                  <td>{{ stamp(run.finished_at) }}</td>
                  <td><span :class="['ap-badge', stateTone(run.status)]">{{ stateLabel(run.status) }}</span></td>
                  <td>
                    <span v-if="run.outcome" :class="['ap-badge', outcomeTone(run.outcome)]">{{ outcomeLabel(run.outcome) }}</span>
                    <span v-else class="ap-muted">—</span>
                  </td>
                  <td>{{ run.step ? stepLabel(run.step) : "—" }}</td>
                  <td>{{ run.reason || "—" }}</td>
                  <td>
                    <details v-if="run.evidence"><summary>证据</summary><pre>{{ run.evidence }}</pre></details>
                    <details v-if="run.checkpoint && run.checkpoint !== '{}'"><summary>确认点</summary><pre>{{ run.checkpoint }}</pre></details>
                    <details v-if="stepsOf(run).length"><summary>步骤开始时间</summary>
                      <ul class="step-times">
                        <li v-for="item in stepsOf(run)" :key="item.key">
                          <span>{{ stepLabel(item.key) }}</span><time>{{ stamp(item.started_at) }}</time>
                        </li>
                      </ul>
                    </details>
                    <span v-if="!run.evidence && (!run.checkpoint || run.checkpoint === '{}') && !stepsOf(run).length" class="ap-muted">—</span>
                  </td>
                </tr>
                <tr v-if="!visibleBatches.length"><td colspan="8" class="empty">还没有批次：这条明细仍在等待启动。</td></tr>
              </tbody>
            </table>
          </div>
        </section>
      </template>
    </aside>
  </div>
</template>
<style scoped>
.step-times {margin:8px 0 0;padding-left:18px;color:var(--ap-muted);font-size:12px}
.step-times li {display:flex;justify-content:space-between;gap:12px;margin:2px 0}
.step-times time {white-space:nowrap}
</style>
