<script setup>
import { computed, ref, watch } from "vue";
import { request, states, stamp, object } from "../api/platform";
const props = defineProps({ executionId: Number });
const page = ref(1), size = 20;
const kind = ref(""), status = ref("");
const items = ref([]), total = ref(0), loading = ref(false), error = ref("");
const kinds = {
  "task.run": "任务", "ziniao.acquire": "申请窗口", "ziniao.release": "归还窗口",
  "ziniao.inspect": "核验窗口", "ziniao.accounts": "账户店铺", "ziniao.verify": "验证连接",
  "ziniao.configure": "保存连接", "ziniao.detect": "检测端口", "script.run": "脚本",
  "tool.call": "工具", "control.cancel": "取消",
};
const pages = computed(() => Math.max(1, Math.ceil(total.value / size)));
let controller;
async function load(target = 1) {
  controller?.abort();
  const current = new AbortController();
  controller = current;
  loading.value = true;
  error.value = "";
  const query = new URLSearchParams({ page: target, page_size: size });
  if (kind.value) query.set("kind", kind.value);
  if (status.value) query.set("status", status.value);
  if (props.executionId) query.set("execution_id", props.executionId);
  try {
    const data = await request("work?" + query, { signal: current.signal });
    if (controller !== current) return;
    items.value = data.items;
    total.value = data.total;
    page.value = data.page;
  } catch (e) {
    if (controller === current && e.name !== "AbortError") error.value = e.message;
  } finally {
    if (controller === current) loading.value = false;
  }
}
watch([kind, status], () => load(1));
watch(() => props.executionId, () => load(1), { immediate: true });
</script>
<template>
  <section class="ap-panel">
    <div class="ap-panelhead">
      <div><h2>执行请求</h2><p class="ap-muted">按需分页读取，不再进入两秒快照。</p></div>
      <span class="ap-muted">{{ loading ? "读取中…" : `共 ${total} 条` }}</span>
    </div>
    <div class="ap-actions work-filters">
      <label>类型
        <select v-model="kind"><option value="">全部</option>
          <option v-for="(label, key) in kinds" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <label>状态
        <select v-model="status"><option value="">全部</option>
          <option v-for="(label, key) in states" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <button class="ap-link" @click="kind = ''; status = ''">清除筛选</button>
    </div>
    <p v-if="error" class="ap-issue" role="alert">{{ error }} <button class="ap-link" @click="load(page)">重试</button></p>
    <div style="overflow:auto"><table style="width:100%;text-align:left">
      <thead><tr><th>请求 / 操作</th><th>时间</th><th>状态</th><th>共享重试预算</th><th>实际原因与证据</th></tr></thead>
      <tbody><tr v-for="r in items" :key="r.id">
        <td>#{{ r.id }} · {{ kinds[r.kind] || r.kind }}<small v-if="r.parent_attempt_id">父尝试 #{{ r.parent_attempt_id }}</small></td>
        <td>{{ stamp(r.created_at) }}</td>
        <td>{{ states[r.status] || r.status }}<small v-if="r.wait_reason">{{ r.wait_reason }}</small></td>
        <td>已用 {{ r.retry_count }} / {{ r.retry_limit }} · 剩余 {{ r.retry_limit - r.retry_count }}</td>
        <td><p v-if="r.error_data">{{ object(r.error_data).error }}</p>
          <details v-if="r.attempts?.length"><summary>完整执行记录</summary><pre v-for="a in r.attempts" :key="a.id">{{ a }}</pre></details></td>
      </tr></tbody>
    </table></div>
    <p v-if="!items.length && !loading && !error" class="ap-muted">暂无请求</p>
    <div class="ap-actions"><button class="ap-btn" :disabled="page === 1 || loading" @click="load(page - 1)">上一页</button><span>{{ page }} / {{ pages }}</span><button class="ap-btn" :disabled="page >= pages || loading" @click="load(page + 1)">下一页</button></div>
  </section>
</template>
<style scoped>
.work-filters {margin: 10px 0 16px; align-items: end}
.work-filters label {display: grid; gap: 6px; font-size: 13px}
.work-filters select {font: inherit; padding: 7px 9px; border: 1px solid var(--ap-line); border-radius: 6px; background: var(--ap-panel); color: var(--ap-text)}
td, th {padding: 10px; vertical-align: top; border-bottom: 1px solid var(--ap-line)}
small {display: block}
pre {max-width: 650px; white-space: pre-wrap; overflow-wrap: anywhere}
</style>
