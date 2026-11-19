<script setup>
import { computed, inject, ref, watch } from "vue";
import { request, stateLabel, stateTone, stamp } from "../api/platform";
const props = defineProps({ id: { type: Number, required: true } });
const emit = defineEmits(["close"]);
const { state } = inject("workbench");
const detail = ref(null), batches = ref([]), error = ref(""), loading = ref(false);
const employeeName = computed(() => {
  const key = detail.value?.employee_key;
  return state.value?.employees?.find((entry) => entry.key === key)?.name || key || "—";
});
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
          <div><dt>店铺</dt><dd>{{ detail.sid || "—" }}</dd></div>
          <div><dt>当前状态</dt><dd><span :class="['ap-badge', stateTone(detail.status)]">{{ stateLabel(detail.status) }}</span></dd></div>
          <div><dt>最近结果</dt><dd>{{ detail.last_result ? stateLabel(detail.last_result) : "尚未产出结果" }}</dd></div>
          <div><dt>原因</dt><dd>{{ detail.reason || "—" }}</dd></div>
          <div><dt>已跑次数</dt><dd>{{ detail.attempts }}</dd></div>
          <div><dt>窗口等待次数</dt><dd>{{ detail.window_waits }}</dd></div>
          <div><dt>临时故障重试</dt><dd>{{ detail.transient_rounds }}</dd></div>
          <div><dt>队内顺序</dt><dd>{{ detail.queue_seq }}</dd></div>
          <div><dt>更新时间</dt><dd>{{ stamp(detail.updated_at) }}</dd></div>
        </dl>
        <section class="drawer-section">
          <h3>payload</h3>
          <pre>{{ payloadText }}</pre>
        </section>
        <section class="drawer-section">
          <h3>全部批次（{{ batches.length }}）</h3>
          <div class="ap-table-wrap">
            <table class="ap-table">
              <thead><tr><th>批次</th><th>开始</th><th>结束</th><th>状态</th><th>原因</th><th>证据 / 确认点</th></tr></thead>
              <tbody>
                <tr v-for="run in batches" :key="run.id">
                  <td>#{{ run.id }}</td>
                  <td>{{ stamp(run.started_at) }}</td>
                  <td>{{ stamp(run.finished_at) }}</td>
                  <td><span :class="['ap-badge', stateTone(run.status)]">{{ stateLabel(run.status) }}</span></td>
                  <td>{{ run.reason || "—" }}</td>
                  <td>
                    <details v-if="run.evidence"><summary>证据</summary><pre>{{ run.evidence }}</pre></details>
                    <details v-if="run.checkpoint && run.checkpoint !== '{}'"><summary>确认点</summary><pre>{{ run.checkpoint }}</pre></details>
                    <span v-if="!run.evidence && (!run.checkpoint || run.checkpoint === '{}')" class="ap-muted">—</span>
                  </td>
                </tr>
                <tr v-if="!batches.length"><td colspan="6" class="empty">还没有批次：这条明细仍在等待启动。</td></tr>
              </tbody>
            </table>
          </div>
        </section>
      </template>
    </aside>
  </div>
</template>
