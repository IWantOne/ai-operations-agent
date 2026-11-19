<script setup>
import { inject, onMounted, ref } from "vue";
import { request } from "../api/platform";
const { state, refresh, navigate } = inject("workbench");
const current = state.value.connection || {};
const company = ref(current.company || "");
const username = ref(current.username || "");
const password = ref("");
const port = ref(current.port || "");
const detecting = ref(false);
const detection = ref("");
async function detectPort() {
  if (detecting.value) return;
  detecting.value = true;
  detection.value = "正在检测本机紫鸟接口…";
  try {
    const result = await request("action", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action:"detect_webdriver", token:state.value.panel.token})
    });
    port.value = result.port;
    detection.value = "已检测到本机 WebDriver，端口已填写。";
  } catch(e) {
    detection.value = e.message;
  } finally { detecting.value = false; }
}
const busy = ref(false), message = ref(""), failed = ref(false);
const open = ref(false);
const headless = ref(false);
const displayBusy = ref(false), displayMessage = ref("");
async function loadSettings() {
  try {
    const data = await request("settings");
    headless.value = Boolean(data.windows?.headless);
  } catch (e) {
    displayMessage.value = e.message;
  }
}
onMounted(loadSettings);
async function saveDisplay() {
  if (displayBusy.value) return;
  displayBusy.value = true;
  displayMessage.value = "";
  try {
    await request("action", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action:"save_window_settings", token:state.value.panel.token,
                           headless:headless.value})
    });
    await refresh();
    displayMessage.value = "已保存，下一次开窗生效。";
  } catch (e) {
    displayMessage.value = e.message;
  } finally { displayBusy.value = false; }
}
async function submit(save) {
  if (busy.value || detecting.value) return;
  if (!port.value) {
    await detectPort();
    if (!port.value) return;
  }
  busy.value = true;
  message.value = "";
  failed.value = false;
  try {
    await request("action", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action:save ? "save_connection" : "verify_connection",
        token:state.value.panel.token, mode:"webdriver", company:company.value,
        username:username.value, password:password.value, port:port.value})
    });
    if (save) {
      password.value = "";
      await refresh();
      message.value = "连接已保存，下次店铺任务将使用此连接。";
    } else {
      message.value = "账号验证通过，已找到当前服务授权的店铺。";
    }
  } catch(e) {
    failed.value = true;
    message.value = e.message;
  } finally { busy.value = false; }
}
</script>
<template>
  <section class="ap-panel connection-panel">
    <div class="ap-panelhead" role="button" tabindex="0" :aria-expanded="open"
         @click="open = !open" @keydown.enter.prevent="open = !open">
      <div><h2>紫鸟连接</h2>
      <p>{{ state.connection ? '已保存 WebDriver · 本机端口 ' + state.connection.port : '尚未配置 WebDriver' }}</p></div>
      <span class="ap-badge">{{ state.connection ? 'WebDriver' : '未配置' }}</span>
      <span class="chev">{{ open ? '▾' : '▸' }}</span>
    </div>
    <div v-show="open">
    <form @submit.prevent="submit(true)" @input="message = ''">
      <fieldset :disabled="busy">
        <label>公司名称<input v-model.trim="company" required /></label>
        <label>紫鸟账号<input v-model.trim="username" required autocomplete="off" /></label>
        <label>密码<input v-model="password" type="password" required autocomplete="new-password" /></label>
        <div class="port-detection">
          <p role="status">{{ detection || (port ? '已保存本机端口 ' + port : '等待检测本机 WebDriver') }}</p>
          <button type="button" class="ap-btn" :disabled="detecting" @click="detectPort">{{ detecting ? '检测中…' : '检测本机端口' }}</button>
        </div>
        <details><summary>高级设置</summary>
          <label>本机 WebDriver 端口<input v-model.number="port" type="number" min="1" max="65535" placeholder="自动检测" @input="detection = ''" /></label>
        </details>
        <p class="ap-muted">验证账号会读取授权店铺列表。保存后，后续任务将使用此连接。</p>
        <div class="connection-actions">
          <button type="button" class="ap-btn" :disabled="detecting" @click="submit(false)">验证账号</button>
          <button type="submit" class="ap-btn primary" :disabled="detecting">保存并使用</button>
        </div>
      </fieldset>
      <p v-if="busy" role="status">正在检查连接…</p>
      <button v-if="state.connection" type="button" class="ap-link" @click="navigate({menu:'resources'})">查看账户与店铺</button>
      <p v-if="message" :role="failed ? 'alert' : 'status'">{{ message }}</p>
    </form>
    <form class="display-mode" @submit.prevent="saveDisplay">
      <fieldset :disabled="displayBusy">
        <label class="check"><input type="checkbox" v-model="headless" />无头打开窗口（不显示窗口）</label>
        <p class="ap-muted">默认有头。无头模式亚马逊可能判定为异常环境，要求重新登录；只影响下一次开窗。</p>
        <div><button type="submit" class="ap-btn">{{ displayBusy ? '保存中…' : '保存显示方式' }}</button></div>
      </fieldset>
      <p v-if="displayMessage" role="status">{{ displayMessage }}</p>
    </form>
    </div>
  </section>
</template>
<style scoped>
.connection-panel {width:100%;margin:0}
.ap-panelhead {cursor:pointer;user-select:none}
.chev {margin-left:8px;color:var(--ap-muted);font-size:12px}
fieldset {padding:0;border:none;display:grid;gap:14px;margin:0}
#agent-console-demo fieldset label {font-size:13px}
input,select {width:100%;font:inherit;padding:8px;border-radius:5px;border:1px solid var(--ap-line);background:var(--ap-panel);color:var(--ap-text)}
.port-detection {display:flex;align-items:center;gap:12px;font-size:13px}
.check {display:flex;align-items:center;gap:8px}
.check input {width:auto}
.display-mode {padding-top:14px;margin-top:14px;border-top:1px solid var(--ap-line)}
summary {cursor:pointer;margin-bottom:8px}
.connection-actions {display:flex;gap:10px}
form>p {padding-top:12px}
[role=alert] {color:var(--ap-red)}
</style>
