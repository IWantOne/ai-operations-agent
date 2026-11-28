<script setup>
import { computed } from "vue";
const props = defineProps({
  steps: { type: Array, default: () => [] },
  done: { type: [Array, String], default: () => [] },
  current: { type: String, default: "" },
  currentStartedAt: { type: Number, default: null },
  finishedAt: { type: Number, default: null },
  running: { type: Boolean, default: false },
  failed: { type: Boolean, default: false },
});
const entries = computed(() => {
  let value = props.done;
  if (typeof value === "string") {
    try { value = JSON.parse(value || "[]"); } catch { value = []; }
  }
  const map = new Map();
  for (const item of Array.isArray(value) ? value : []) {
    if (item && item.key) map.set(String(item.key), item.started_at);
  }
  return map;
});
const currentIndex = computed(() => props.steps.findIndex((step) => step.key === props.current));
const currentEntry = computed(() => (currentIndex.value >= 0 ? props.steps[currentIndex.value] : null));
function stateOf(step, index) {
  if (entries.value.has(step.key)) return step.key === props.current ? "current" : "done";
  if (step.key === props.current) return "current";
  if (currentIndex.value >= 0 && index < currentIndex.value) return "done";
  return "pending";
}
function elapsed(seconds) {
  if (!seconds) return "";
  if (!props.running && !props.finishedAt) return "";
  const end = props.running ? Date.now() / 1000 : props.finishedAt;
  const minutes = Math.max(0, Math.floor((end - seconds) / 60));
  return minutes < 1 ? "不到 1 分钟" : `${minutes} 分钟`;
}
</script>
<template>
  <div v-if="steps.length" class="step-progress" :class="{ failed }">
    <div v-for="(step, index) in steps" :key="step.key"
         :class="['step-item', stateOf(step, index)]">
      <span class="step-dot">{{ stateOf(step, index) === "done" ? "✓" :
        stateOf(step, index) === "current" ? "●" : "○" }}</span>
      <span class="step-label">{{ step.label }}</span>
      <small v-if="step.key === current" class="step-elapsed">
        {{ elapsed(currentStartedAt || entries.get(step.key)) }}
      </small>
    </div>
  </div>
</template>
<style scoped>
.step-progress { display:flex; flex-wrap:wrap; gap:6px 12px; margin-top:6px; }
.step-item { display:inline-flex; align-items:center; gap:4px; color:var(--ap-muted); font-size:12px; }
.step-dot { font-size:11px; }
.step-item.done { color:var(--ap-green, #218739); }
.step-item.current { color:var(--ap-blue, #116dff); font-weight:600; }
.step-item.current.failed { color:var(--ap-red); }
.step-progress.failed .step-item.current { color:var(--ap-red); }
.step-elapsed { color:var(--ap-muted); font-weight:400; }
</style>
