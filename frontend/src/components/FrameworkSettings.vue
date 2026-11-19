<script setup>
import { inject, onMounted, reactive, ref } from "vue";
import { request } from "../api/platform";
const { action, busy } = inject("workbench");
const form = reactive({ concurrency: 5, detail_timeout_seconds: 2400,
  borrow_timeout_seconds: 300, window_lease_seconds: 3600, pull_timeout_seconds: 1800 });
const fields = [
  { key: "concurrency", label: "并发上限", hint: "同时运行的明细条数，1–20；同店铺串行不随此值改变。" },
  { key: "detail_timeout_seconds", label: "明细超时（秒）", hint: "单条明细最长运行时间；超时未提交记失败。" },
  { key: "borrow_timeout_seconds", label: "借窗超时（秒）", hint: "等待紫鸟窗口的最长时间；超时回队尾。" },
  { key: "window_lease_seconds", label: "租约时长（秒）", hint: "必须大于明细超时 + 借窗超时。" },
  { key: "pull_timeout_seconds", label: "拉取超时（秒）", hint: "拉取阶段单次运行上限；失败不自动重试。" },
];
const loading = ref(true), saving = ref(false), message = ref(""), failed = ref(false);

async function load() {
  loading.value = true;
  failed.value = false;
  try {
    const data = await request("settings");
    for (const field of fields) form[field.key] = data.framework?.[field.key] ?? form[field.key];
  } catch (e) {
    failed.value = true;
    message.value = e.message;
  } finally {
    loading.value = false;
  }
}
async function save() {
  if (saving.value) return;
  saving.value = true;
  message.value = "";
  failed.value = false;
  try {
    const payload = Object.fromEntries(fields.map((field) => [field.key, form[field.key]]));
    await action("save_framework_settings", payload);
    message.value = "运行参数已保存；新值对之后领取的明细生效，不追溯已运行执行。";
    await load();
  } catch (e) {
    failed.value = true;
    message.value = e.message;
  } finally {
    saving.value = false;
  }
}
onMounted(load);
</script>
<template>
  <section class="stage-panel">
    <div class="stage-head"><div><h2>运行参数</h2><p>并发与四个时限集中在服务端校验；改完只影响之后领取的明细。</p></div></div>
    <form style="padding: 18px 20px" @submit.prevent="save">
      <p v-if="loading" class="ap-muted">正在读取运行参数…</p>
      <div v-else class="framework-grid">
        <label v-for="field in fields" :key="field.key">
          {{ field.label }}
          <input v-model.number="form[field.key]" type="number" :name="field.key" min="1" step="1" />
          <small class="ap-muted">{{ field.hint }}</small>
        </label>
      </div>
      <div class="form-actions">
        <button class="ap-btn" type="submit" :disabled="saving || busy || loading">{{ saving ? "保存中…" : "保存运行参数" }}</button>
        <span class="ap-muted">明细超时 + 借窗超时必须小于租约时长。</span>
      </div>
      <p v-if="message" class="form-message" :class="{ error: failed }" :role="failed ? 'alert' : 'status'">{{ message }}</p>
    </form>
  </section>
</template>
