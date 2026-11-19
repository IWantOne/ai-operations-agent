<script setup>
import { computed, inject, onMounted } from "vue";
import { stamp, windowLabel, windowTone } from "../api/platform";
const { state, route, navigate, accountOverview, accountLoading, accountError, loadAccounts } = inject("workbench");
const id = computed(() => String(route.value.shop || ""));
const shop = computed(() => accountOverview.value?.shops.find((item) => String(item.id) === id.value));
const lease = computed(() => (state.value.windows || []).find((item) => String(item.shop_id) === id.value));
const employeeName = (key) => state.value.employees?.find((entry) => entry.key === key)?.name || key || "—";
// 直接打开 ?menu=resources&shop=… 时没有经过账户页，必须自己把店铺信息读一次。
onMounted(() => loadAccounts());
</script>
<template>
  <div class="ap-back"><button class="ap-link" @click="navigate({ menu: 'resources' })">← 店铺列表</button></div>
  <section class="stage-panel">
    <div class="stage-head">
      <div><h1>{{ shop?.name || '店铺 ' + id }}</h1><p class="ap-muted">店铺 ID {{ id }}</p></div>
      <button class="ap-btn" :disabled="accountLoading" @click="loadAccounts(true)">{{ accountLoading ? '读取中…' : '刷新店铺信息' }}</button>
    </div>
    <p v-if="accountError" class="ap-issue" role="alert">{{ accountError }}{{ accountOverview ? ' 当前显示上次读取的店铺信息。' : '' }}</p>
    <p v-else-if="accountLoading && !shop" class="ap-muted" role="status">正在读取店铺信息…</p>
    <p v-else-if="!shop" class="ap-muted">当前账户未返回此店铺。可刷新店铺信息或检查连接账户。</p>
    <dl v-if="shop" class="pull-facts">
      <div><dt>店铺来源</dt><dd>{{ shop.provider === 'ziniao' ? '紫鸟' : '未标注' }}</dd></div>
      <div><dt>平台</dt><dd>{{ shop.platform }}</dd></div>
      <div><dt>店铺账号</dt><dd>{{ shop.account || '未提供' }}</dd></div>
      <div><dt>有效状态</dt><dd>{{ shop.expired === true ? '已过期' : shop.expired === false ? '未过期' : '待核验' }}</dd></div>
      <div><dt>窗口状态</dt><dd>{{ shop.running === true ? '已打开' : shop.running === false ? '已关闭' : '待核验' }}</dd></div>
    </dl>
    <p v-if="accountOverview?.window_error" class="ap-issue" role="status">{{ accountOverview.window_error }}</p>
  </section>

  <section class="stage-panel" style="margin-top: 16px">
    <div class="stage-head"><div><h2>当前租约</h2><p>店铺 ID 与租约的 shop_id 对应；明细按 sid 归属，在员工页查看。</p></div></div>
    <dl v-if="lease" class="pull-facts">
      <div><dt>状态</dt><dd><span :class="['ap-badge', windowTone(lease.status)]">{{ windowLabel(lease.status) }}</span></dd></div>
      <div><dt>批次</dt><dd>{{ lease.run_id ? "#" + lease.run_id : "—" }}</dd></div>
      <div><dt>到期时间</dt><dd>{{ stamp(lease.expires_at) }}</dd></div>
      <div><dt>错误原因</dt><dd>{{ lease.error_message || "—" }}</dd></div>
    </dl>
    <p v-else class="empty">当前无借用：没有工作台租约占用此店铺。</p>
  </section>
</template>
