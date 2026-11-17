<script setup>
import { computed, inject, ref } from "vue";
import { attempts, object, when } from "../api/platform";
import ManagerDialog from "../components/ManagerDialog.vue";

const { state, navigate, action, busy } = inject("workbench");
const editor = ref(null);
const gridStyle = { gridTemplateColumns: "minmax(0,1fr) 110px 100px 90px 130px 130px 56px" };
const employees = computed(() => new Map((state.value.employees || []).map((e) => [e.key, e.name])));

function interval(seconds) {
  const value = Number(seconds) || 0;
  if (value % 3600 === 0) return value / 3600 + " 小时";
  if (value % 60 === 0) return value / 60 + " 分钟";
  return value + " 秒";
}

function rule(plan) {
  return plan.cron ? "cron " + plan.cron : "每 " + interval(plan.interval_seconds);
}

// 一条定时 = 一个任务的一个计划；下次触发时间来自调度器写回的 schedule_next。
const rows = computed(() => {
  const result = [];
  for (const task of state.value.tasks || []) {
    const data = object(task.sync_data);
    for (const plan of data.schedules || []) {
      result.push({
        id: task.id + ":" + plan.key,
        task,
        plan,
        next: (data.schedule_next || {})[plan.key],
        last: attempts(state.value, task)[0]?.started_at,
        enabled: Boolean(task.enabled),
      });
    }
  }
  return result.sort((a, b) => (a.next || 0) - (b.next || 0));
});

function edit(task) { editor.value = { action: "edit_task", record: task }; }
</script>

<template>
  <div class="ap-heading">
    <div>
      <h1>定时</h1>
      <p>共 {{ rows.length }} 个定时计划，覆盖 {{ new Set(rows.map((row) => row.task.id)).size }} 个任务。</p>
    </div>
  </div>
  <p v-if="state.settings?.scheduler && !state.settings.scheduler.auto" class="ap-issue" role="status">
    自动任务已停：下面的计划不会触发，手动运行不受影响。
    <button class="ap-btn" :disabled="busy" @click="action('save_scheduler_settings', 0, {auto: true})">恢复自动任务</button>
  </p>
  <div class="ap-panel">
    <div class="ap-table">
      <div class="ap-trow ap-thead" :style="gridStyle">
        <span>任务</span><span>员工</span><span>定时计划</span><span>触发规则</span>
        <span>下次触发</span><span>最近一次</span><span></span>
      </div>
      <div v-for="row in rows" :key="row.id" class="ap-trow-item" :style="gridStyle">
        <button class="ap-link" @click="navigate({ menu: 'employees', owner: row.task.employee_key, task: row.task.id })">
          {{ row.task.name }}
        </button>
        <span>{{ employees.get(row.task.employee_key) || row.task.employee_key }}</span>
        <span>{{ row.plan.key }}</span>
        <span :title="rule(row.plan)">{{ rule(row.plan) }}</span>
        <span>{{ row.enabled ? when(row.next) : "任务已停用" }}</span>
        <span>{{ when(row.last) }}</span>
        <span class="ap-tact"><button class="ap-link" @click="edit(row.task)">调整</button></span>
      </div>
      <p v-if="!rows.length" class="ap-muted">还没有任何定时计划。在任务编辑里添加。</p>
    </div>
  </div>
  <ManagerDialog v-if="editor" :action="editor.action" :record="editor.record"
                 @saved="editor = null" @close="editor = null" />
</template>

<style scoped>
.ap-table {display:grid}
.ap-trow, .ap-trow-item {display:grid;align-items:center;gap:12px;padding:11px 4px;font-size:13px;min-width:0}
.ap-trow > *, .ap-trow-item > * {min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ap-thead {color:var(--ap-muted);font-size:12px;padding-bottom:6px;border-bottom:1px solid var(--ap-line)}
.ap-trow-item {border-bottom:1px solid var(--ap-line)}
.ap-tact {display:flex;justify-content:flex-end}
</style>
