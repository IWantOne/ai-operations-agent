<script setup>
import { ref } from "vue";
import ZiniaoConnection from "../components/ZiniaoConnection.vue";
import ToolSettings from "../components/ToolSettings.vue";
import FrameworkSettings from "../components/FrameworkSettings.vue";
const categories = { ziniao: "紫鸟连接", tools: "工具与集成", framework: "运行参数" };
const tab = ref("ziniao");
</script>
<template>
  <div class="ap-heading">
    <div><h1>配置</h1><p>连接、工具与运行参数分开保存；保存后按各页说明的时点生效。</p></div>
  </div>
  <div class="ap-tabs" style="margin-bottom: 18px">
    <button v-for="(label, key) in categories" :key="key" :aria-pressed="tab === key" @click="tab = key">
      {{ label }}
    </button>
  </div>
  <ZiniaoConnection v-if="tab === 'ziniao'" />
  <ToolSettings v-else-if="tab === 'tools'" />
  <FrameworkSettings v-else />
</template>
