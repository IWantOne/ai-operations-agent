<script setup>
import { computed, inject, ref } from "vue";
import { countsFor, cronLabel, stateLabel, when } from "../api/platform";
const { state, navigate, action, busy } = inject("workbench");
const attention = computed(() => state.value.queue?.attention || []);
const employees = computed(() => state.value.employees || []);
const failed = computed(() => attention.value.length);
const total = computed(() => failed.value >= 500 ? "500+" : String(failed.value));
const pulls = computed(() => state.value.pulls || {});
const error = ref("");

function counts(employee) {
  return countsFor(state.value, employee);
}
function pullOf(key) {
  return pulls.value[key];
}
function pullText(key) {
  const row = pullOf(key);
  if (!row) return "尚未拉取";
  return `${stateLabel(row.status)} · ${when(row.finished_at || row.started_at)}`;
}
async function toggleAuto() {
  error.value = "";
  try {
    await action("auto", { enabled: !state.value.auto });
  } catch (e) {
    error.value = e.message;
  }
}
</script>
<template>
  <div class="ap-heading">
    <div>
      <h1>总览</h1>
      <p>失败和需人工的明细放在最前面；其余信息都是次要的。</p>
    </div>
    <div class="auto-row">
      <span :class="['ap-badge', state.auto ? 'succeeded' : 'queued']">自动任务：{{ state.auto ? "开" : "停" }}</span>
      <button class="ap-btn" :class="{ paused: !state.auto }" :disabled="busy" @click="toggleAuto">
        {{ state.auto ? "停止自动任务" : "开启自动任务" }}
      </button>
    </div>
  </div>
  <p v-if="error" class="ap-issue" role="alert">{{ error }}</p>

  <button class="ap-big" @click="navigate({ menu: 'employees', attention: '1' })">
    <strong>{{ total }}</strong>
    <span>{{ stateLabel("FAILED") }} + {{ stateLabel("NEEDS_REVIEW") }}</span>
    <small>点击查看这些明细 →</small>
  </button>

  <section class="stage-panel" style="margin-top: 22px">
    <div class="stage-head">
      <div><h2>员工</h2><p>每张卡片只汇总当前队列、今日成功和失败/需人工；最近一次拉取显示在底部。</p></div>
      <span class="ap-muted">{{ employees.length }} 位员工</span>
    </div>
    <div v-if="employees.length" class="employee-grid" style="padding: 18px 20px">
      <button v-for="employee in employees" :key="employee.key" class="employee-card"
              @click="navigate({ menu: 'employees', owner: employee.key })">
        <div>
          <h2>{{ employee.name }}</h2>
          <p class="ap-muted">{{ cronLabel(employee.cron) }} · {{ employee.needs_window ? "需要紫鸟窗口" : "不需要窗口" }}</p>
        </div>
        <div class="employee-counts">
          <div><b>{{ counts(employee.key).QUEUED }}</b><span>{{ stateLabel("QUEUED") }}</span></div>
          <div><b>{{ counts(employee.key).RUNNING }}</b><span>{{ stateLabel("RUNNING") }}</span></div>
          <div><b>{{ counts(employee.key).SUCCEEDED_TODAY }}</b><span>今日{{ stateLabel("SUCCEEDED") }}</span></div>
          <div><b>{{ counts(employee.key).FAILED }}</b><span>{{ stateLabel("FAILED") }}</span></div>
          <div><b>{{ counts(employee.key).NEEDS_REVIEW }}</b><span>{{ stateLabel("NEEDS_REVIEW") }}</span></div>
        </div>
        <div class="employee-pull">
          最近拉取：<strong>{{ pullText(employee.key) }}</strong>
          <template v-if="pullOf(employee.key)?.reason"> · {{ pullOf(employee.key).reason }}</template>
        </div>
      </button>
    </div>
    <div v-else class="empty">还没有成功加载的员工。先在员工目录补 manifest。</div>
  </section>
</template>
