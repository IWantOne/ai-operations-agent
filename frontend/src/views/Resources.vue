<script setup>
import { computed, inject, onMounted, ref } from "vue";
import AccountOverview from "../components/AccountOverview.vue";
import ShopDetail from "../components/ShopDetail.vue";
import ShopLink from "../components/ShopLink.vue";
import { request, stamp, windowLabel, windowTone } from "../api/platform";
import { payload } from "../api/logPresentation";
const { state, route, navigate, action, busy } = inject("workbench");
const tabs = { windows: "当前租约", shops: "浏览器与账户" };
const tab = computed({
  get: () => (Object.hasOwn(tabs, route.value.tab) ? route.value.tab : "windows"),
  set: (value) => navigate({ menu: "resources", tab: value }),
});
const windows = computed(() => state.value.windows || []);
const foreign = ref([]), logError = ref(""), inspectError = ref(""), inspected = ref(null);
const inspecting = ref(0);

async function loadForeign() {
  logError.value = "";
  try {
    const data = await request("logs/query?q=FOREIGN_CLOSED&page_size=20");
    foreign.value = data.items || [];
  } catch (e) {
    logError.value = e.message;
  }
}
async function inspect(row) {
  inspectError.value = "";
  inspected.value = null;
  inspecting.value = row.id;
  try {
    inspected.value = await action("inspect_window", { id: row.id });
    await loadForeign();
  } catch (e) {
    inspectError.value = e.message;
  } finally {
    inspecting.value = 0;
  }
}
function logFields(row) {
  const data = payload(row) || {};
  return {
    shop: data.shop_id || "—",
    window: data.window_ref || "—",
    detail: data.detail_id || "—",
    employee: data.employee || "—",
  };
}
onMounted(loadForeign);
</script>
<template>
  <ShopDetail v-if="route.shop" />
  <template v-else>
    <div class="ap-heading">
      <div><h1>紫鸟窗口</h1><p>只显示工作台借出的当前租约；残留窗口由框架关闭并记 FOREIGN_CLOSED。</p></div>
      <span class="ap-muted">当前租约 {{ windows.length }} 个</span>
    </div>
    <div class="ap-tabs" role="tablist" aria-label="紫鸟窗口分区">
      <button v-for="(label, key) in tabs" :key="key" :aria-pressed="tab === key" @click="tab = key">{{ label }}</button>
    </div>

    <template v-if="tab === 'windows'">
      <section class="stage-panel">
        <div class="stage-head"><div><h2>当前租约</h2><p>CLOSING 表示归还失败或回收中；核验只读取窗口状态。</p></div></div>
        <div class="ap-table-wrap">
          <table class="ap-table lease-table">
            <thead><tr><th>店铺</th><th>状态</th><th>到期时间</th><th>错误原因</th><th>批次</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="row in windows" :key="row.id">
                <td><ShopLink :id="String(row.shop_id)" /></td>
                <td><span :class="['ap-badge', windowTone(row.status)]">{{ windowLabel(row.status) }}</span></td>
                <td>{{ stamp(row.expires_at) }}</td>
                <td>{{ row.error_message || "—" }}</td>
                <td>{{ row.run_id ? "#" + row.run_id : "—" }}</td>
                <td>
                  <button v-if="row.status === 'CLOSING'" class="ap-btn" :disabled="busy || inspecting === row.id"
                          @click="inspect(row)">{{ inspecting === row.id ? "核验中…" : "核验" }}</button>
                  <span v-else class="ap-muted">—</span>
                </td>
              </tr>
              <tr v-if="!windows.length"><td colspan="6" class="empty">当前没有工作台借出的窗口。</td></tr>
            </tbody>
          </table>
        </div>
      </section>
      <p v-if="inspectError" class="ap-issue" role="alert">{{ inspectError }}</p>
      <section v-if="inspected" class="stage-panel" style="margin-top: 14px">
        <div class="stage-head"><div><h2>核验结果</h2><p>租约 #{{ inspected.lease?.id }} · {{ inspected.window_ref || "—" }}</p></div></div>
        <dl class="pull-facts">
          <div><dt>窗口状态</dt><dd>{{ inspected.observed || "未提供" }}</dd></div>
          <div><dt>店铺窗口</dt><dd>{{ inspected.windows?.length ?? 0 }} 个</dd></div>
          <div><dt>核验时间</dt><dd>{{ stamp(inspected.checked_at) }}</dd></div>
        </dl>
      </section>

      <section class="stage-panel" style="margin-top: 18px">
        <div class="stage-head">
          <div><h2>最近的 FOREIGN_CLOSED</h2><p>框架关闭非工作台窗口后的记录；不表示当前仍有残留。</p></div>
          <button class="ap-link" @click="loadForeign">刷新日志</button>
        </div>
        <p v-if="logError" class="ap-issue" role="alert">{{ logError }}</p>
        <div class="ap-table-wrap">
          <table class="ap-table foreign-table">
            <thead><tr><th>时间</th><th>店铺</th><th>窗口</th><th>明细 / 员工</th></tr></thead>
            <tbody>
              <tr v-for="row in foreign" :key="row.source + ':' + row.id">
                <td>{{ stamp(row.occurred_at) }}</td>
                <td>{{ logFields(row).shop }}</td>
                <td>{{ logFields(row).window }}</td>
                <td>{{ logFields(row).detail }} / {{ logFields(row).employee }}</td>
              </tr>
              <tr v-if="!foreign.length"><td colspan="4" class="empty">没有关闭残留窗口的记录。</td></tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>

    <AccountOverview v-else />
  </template>
</template>
