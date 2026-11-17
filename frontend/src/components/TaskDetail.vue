<script setup>
import { computed, inject, reactive, ref, watch } from "vue";
import { attempts, request, when } from "../api/platform";
const props = defineProps({ task: { type: Object, required: true } });
const { state, action, busy, navigate } = inject("workbench");

const rows = computed(() => attempts(state.value, props.task));
const latest = computed(() => rows.value[0]);
const pending = computed(() =>
  state.value.requests.filter(
    (r) => r.task_id === props.task.id && r.status === "PENDING",
  ),
);
const active = (row) => Boolean(row) && ["STARTING", "RUNNING", "PAUSED"].includes(row.raw_status);

const logs = reactive({});
const logErrors = reactive({});

const time = (seconds) => when(seconds);

const detail = ref(null);
const detailError = ref("");
// 任务类型由注册时声明；明细加载后由服务端校验，前端不用再猜。
const kind = computed(() => detail.value?.kind || props.task.detail || "");
// 每次执行的状态词表由明细声明；业务台账状态（如差评/索赔）继续用 detail.status。
const runStatus = computed(() => detail.value?.run_status || detail.value?.status);
async function loadDetail() {
  detail.value = null;
  detailError.value = "";
  try {
    detail.value = (await request("details?task_id=" + props.task.id)).detail;
  } catch (e) {
    detailError.value = e.message;
  }
}
watch(() => props.task.id, (id, previous) => {
  if (previous !== undefined) {
    for (const key of Object.keys(logs)) delete logs[key];
    for (const key of Object.keys(logErrors)) delete logErrors[key];
  }
  loadDetail();
}, { immediate: true });
const detailRows = computed(() => detail.value?.rows || []);
// 整列都是空值就不显示，避免空列把表格撑得像没数据。
const visibleColumns = computed(() => {
  const columns = detail.value?.columns || [];
  return columns.filter((column) =>
    detailRows.value.some((row) => {
      const value = row[column.key];
      return value !== null && value !== undefined && value !== "";
    }),
  );
});
const gridStyle = computed(() => {
  const widths = visibleColumns.value.map((column) => column.width || "minmax(0,1fr)");
  return { gridTemplateColumns: `14px ${widths.join(" ")} 64px` };
});
function cellText(row, column) {
  const value = row[column.key];
  if (value === null || value === undefined || value === "") return "";
  const text = column.type === "time" ? time(value) : String(value);
  return column.suffix ? text + column.suffix : text;
}
const rowActionVisible = (row) => {
  const rule = detail.value?.row_action?.when;
  return rule ? (rule.in || []).includes(row[rule.key]) : true;
};
// 明细的「未完成 / 全部 / 已完成」只看这个任务自己的台账。
const view = ref("incomplete");
const doneStatuses = computed(() => new Set(detail.value?.completed || []));
const isDone = (row) =>
  detail.value?.status?.key ? doneStatuses.value.has(row[detail.value.status.key]) : false;
const counts = computed(() => {
  const total = detailRows.value.length;
  const done = detailRows.value.filter(isDone).length;
  return { incomplete: total - done, all: total, done };
});
const filteredRows = computed(() => {
  if (kind.value !== "cases" || view.value === "all") return detailRows.value;
  return detailRows.value.filter((row) => isDone(row) === (view.value === "done"));
});
watch(() => props.task.id, () => {
  view.value = "incomplete";
  expandedCase.value = null;
  expandedRun.value = null;
});
const expandedCase = ref(null);
const expandedRun = ref(null);
const expandable = (row) =>
  kind.value !== "runs" && Boolean(row.execution_id || row.runs?.length || row.reason);
function toggleCase(item) {
  if (!expandable(item)) return;
  expandedCase.value = expandedCase.value === item.id ? null : item.id;
  expandedRun.value = null;
}
async function toggleRun(run) {
  if (!run.execution_id) return;
  if (expandedRun.value === run.id) {
    expandedRun.value = null;
    return;
  }
  expandedRun.value = run.id;
  if (!logs[run.execution_id]) {
    try {
      logs[run.execution_id] = await request("logs?execution_id=" + run.execution_id);
    } catch (e) {
      logErrors[run.execution_id] = e.message;
    }
  }
}
</script>
<template>
  <div class="ap-inlineexecution">
    <div v-if="detail || active(latest)" class="ap-detailhead">
      <div class="ap-detailtitle">
        <h2 v-if="detail">{{ detail.title }}</h2>
        <span v-if="detail" class="ap-muted">{{ detail.summary }}</span>
        <button v-if="detail?.action" class="ap-btn" :disabled="busy"
                @click="action(detail.action.name, task.id, {input_data: detail.action.input})">
          {{ detail.action.label }}
        </button>
      </div>
      <div v-if="latest && (active(latest) || latest.resume_enabled)" class="ap-actions">
        <template v-if="active(latest)">
          <button class="ap-btn" :disabled="busy"
                  @click="action(latest.raw_status === 'PAUSED' ? 'resume' : 'pause', latest.id)">
            {{ latest.raw_status === "PAUSED" ? "继续" : "暂停" }}
          </button>
          <button class="ap-btn" :disabled="busy"
                  @click="action('cancel', latest.request_id)">结束</button>
        </template>
        <button v-else class="ap-btn" :disabled="busy"
                @click="action('continue', latest.id)">从业务进度续跑</button>
      </div>
    </div>

    <div v-if="kind === 'cases'" class="ap-taskfilters">
      <div class="ap-tabs" aria-label="明细状态">
        <button v-for="(label, key) in { incomplete: '未完成', all: '全部', done: '已完成' }"
                :key="key" :aria-pressed="view === key" @click="view = key">
          {{ label }} <span class="ap-count">{{ counts[key] }}</span>
        </button>
      </div>
    </div>

    <div v-for="r in pending" :key="r.id" class="ap-issue">
      请求 #{{ r.id }} · 等待派发
      <button class="ap-btn" :disabled="busy" @click="action('cancel', r.id)">取消排队</button>
    </div>

    <div v-if="detail" class="ap-cases">
      <div class="ap-table">
        <div class="ap-trow ap-thead" :style="gridStyle">
          <span></span>
          <span v-for="column in visibleColumns" :key="column.key">{{ column.label }}</span>
          <span></span>
        </div>
        <div v-for="row in filteredRows" :key="row.id" class="ap-titem">
          <div class="ap-trow" :class="{ open: expandedCase === row.id, clickable: expandable(row) }"
               :style="gridStyle" @click="expandable(row) && toggleCase(row)">
            <span class="ap-caret">{{ expandable(row) ? (expandedCase === row.id ? "▾" : "▸") : "" }}</span>
            <span v-for="column in visibleColumns" :key="column.key"
                  :class="{ 'ap-tnum': column.type === 'time' }" :title="cellText(row, column)">
              <span v-if="column.key === detail.status.key"
                    :class="['ap-badge', detail.status.tones[row[column.key]] || 'queued']">
                {{ detail.status.labels[row[column.key]] || row[column.key] }}
              </span>
              <template v-else>{{ cellText(row, column) }}</template>
            </span>
            <span class="ap-tact">
              <button v-if="detail.row_action && rowActionVisible(row)" class="ap-btn" :disabled="busy"
                      @click.stop="action(detail.row_action.name, row.id, { task_id: task.id })">
                {{ detail.row_action.label }}
              </button>
              <button v-else-if="row.execution_id"
                      class="ap-link" @click.stop="navigate({ menu: 'logs', execution_id: row.execution_id })">日志</button>
            </span>
          </div>
          <div v-if="expandedCase === row.id" class="ap-tree-exec">
            <p v-if="row.reason" class="ap-case-reason"><strong>原因：</strong>{{ row.reason }}</p>
            <template v-if="row.runs?.length">
              <div v-for="run in row.runs" :key="run.id" class="ap-run">
                <div class="ap-run-line" @click.stop="toggleRun(run)">
                  <span class="ap-caret">{{ run.execution_id ? (expandedRun === run.id ? "▾" : "▸") : "" }}</span>
                  <strong>执行 #{{ run.execution_id || "—" }}</strong>
                  <span class="ap-run-time">{{ time(run.at) }}</span>
                  <span :class="['ap-badge', runStatus.tones[run.status] || 'queued']">
                    {{ runStatus.labels[run.status] || run.status }}
                  </span>
                  <span v-if="run.stage_label" class="ap-run-stage">{{ run.stage_label }}</span>
                  <span class="ap-run-reason">{{ run.reason || "" }}</span>
                </div>
                <div v-if="expandedRun === run.id" class="ap-run-logs">
                  <button v-if="run.execution_id" class="ap-link ap-run-loglink"
                          @click.stop="navigate({ menu: 'logs', execution_id: run.execution_id })">查看完整日志</button>
                  <div v-if="logs[run.execution_id]?.length" class="ap-timeline">
                    <div class="ap-timeline-track">
                      <button v-for="l in logs[run.execution_id]" :key="l.table + ':' + l.id"
                              :class="['ap-node', l.level === 'ERROR' ? 'failed'
                                : l.action === 'window_wait' ? 'wait' : 'step']">
                        <time>{{ time(l.occurred_at) }}</time>
                        <span class="ap-node-symbol">{{ l.level === "ERROR" ? "!" : l.action === "window_wait" ? "◷" : "✓" }}</span>
                        <strong>{{ l.action }}</strong>
                        <small>{{ l.table }}</small>
                      </button>
                    </div>
                  </div>
                  <p v-else-if="logErrors[run.execution_id]" role="alert">{{ logErrors[run.execution_id] }}</p>
                  <p v-else class="ap-muted">这次执行没有步骤记录</p>
                </div>
              </div>
            </template>
            <template v-else-if="row.execution_id">
              <p class="ap-muted">这条记录没有处理历史（旧数据），当前批次：执行 #{{ row.execution_id }}</p>
            </template>
            <template v-else-if="!row.reason">
              <p class="ap-muted">这条还没有关联执行（等待处理）</p>
            </template>
          </div>
        </div>
        <p v-if="!filteredRows.length" class="ap-muted">暂无记录</p>
      </div>
    </div>
    <p v-if="detailError" role="alert">{{ detailError }}</p>
    <p v-else-if="!detail && !latest && !pending.length" class="ap-muted">此任务还没有执行记录，也还没有登记明细。</p>
  </div>
</template>

<style scoped>
.ap-detailhead {display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:16px}
.ap-detailtitle {display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;min-width:0}
.ap-detailtitle h2 {margin:0}
.ap-detailhead .ap-actions {display:flex;gap:8px;flex-wrap:wrap;margin:0}
.ap-taskfilters {margin:10px 0 2px}
.ap-count {color:var(--ap-muted);font-variant-numeric:tabular-nums}
.ap-cases {margin-top:12px}
.ap-table {margin:8px 0 0}
.ap-trow {display:grid;align-items:center;gap:10px;padding:8px 4px;font-size:13px;min-width:0}
.ap-trow > span {min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ap-thead {color:var(--ap-muted);font-size:12px;padding-bottom:4px;border-bottom:1px solid var(--ap-line)}
.ap-trow.clickable {cursor:pointer}
.ap-trow.clickable:hover, .ap-trow.open {background:var(--ap-soft)}
.ap-titem {border-bottom:1px solid var(--ap-line)}
.ap-tnum {color:var(--ap-muted);font-variant-numeric:tabular-nums;text-align:right}
.ap-tact {display:flex;justify-content:flex-end}
.ap-caret {width:12px;flex:none;color:var(--ap-muted)}
.ap-tree-exec {padding:6px 4px 12px 34px;background:var(--ap-soft);border-top:1px solid var(--ap-line)}
.ap-case-reason {padding:9px 0 10px;font-size:13px;line-height:1.65;white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}
.ap-case-reason strong {margin-right:2px;font-weight:500;color:var(--ap-muted)}
.ap-run {border-top:1px dashed var(--ap-line)}
.ap-run:first-child {border-top:none}
.ap-run-line {display:flex;align-items:center;gap:8px;padding:4px 0;cursor:pointer;font-size:13px}
.ap-run-line:hover {background:var(--ap-panel)}
.ap-run-time {color:var(--ap-muted);font-variant-numeric:tabular-nums}
.ap-run-stage {color:var(--ap-text);font-size:12px}
.ap-run-reason {flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ap-muted)}
.ap-run-logs {padding:4px 0 8px 20px}
.ap-run-loglink {display:inline-block;margin-bottom:6px;font-size:12px}
</style>
