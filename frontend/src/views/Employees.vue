<script setup>
import { computed, inject, ref, watch } from "vue";
import { attempts, executionCount, taskStage, taskLabel } from "../api/platform";
import TaskDetail from "../components/TaskDetail.vue";
import ManagerDialog from "../components/ManagerDialog.vue";
const { state, route, navigate, accountOverview, action, busy } = inject("workbench");
const employees = computed(() => state.value.employees || []);
const query = ref("");
const directory = computed(() => {
  const term = query.value.trim().toLocaleLowerCase();
  return employees.value.filter(entry => [entry.name, entry.description, entry.key]
    .some(value => String(value || "").toLocaleLowerCase().includes(term)));
});
const employee = (key) => employees.value.find((entry) => entry.key === key);
const editor = ref(null);
function edit(actionName, record) { editor.value = {action: actionName, record}; }
function saved(result) {
  const actionName = editor.value.action;
  const taskId = result.id || editor.value.record.id;
  editor.value = null;
  if (actionName === "create_task" || actionName === "edit_task") {
    openOwner(owner.value, {task: taskId});
    defaultOpen();
  }
}
const owner = computed(() => route.value.owner);
const owned = (key) => state.value.tasks.filter((t) => t.employee_key === key);
const count = (list, status) =>
  list.filter((t) => taskStage(t) === status).length;
function day(offset) {
  const date = new Date();
  date.setDate(date.getDate() + offset);
  return date.toDateString();
}
const yesterday = (list) =>
  list.filter(
    (t) =>
      t.board_column !== "done" &&
      new Date(t.created_at * 1000).toDateString() === day(-1),
  ).length;
const rank = { failed: 0, queued: 1, running: 2, done: 3 };
// 任务本身就是最外层：不再按店铺分组，也不再按日期/状态筛任务。
const visible = computed(() =>
  owned(owner.value)
    .slice()
    .sort(
      (a, b) =>
        rank[a.board_column] - rank[b.board_column] ||
        a.created_at - b.created_at ||
        a.id - b.id,
    ),
);
const openTasks = ref(new Set());
const menu = ref(null);
function defaultOpen() {
  const chosen =
    visible.value.find((t) => String(t.id) === route.value.task) ||
    visible.value[0];
  openTasks.value = new Set(chosen ? [chosen.id] : []);
}
watch(
  route,
  () => {
    menu.value = null;
    defaultOpen();
  },
  { immediate: true },
);

function toggle(set, key) {
  set.has(key) ? set.delete(key) : set.add(key);
}
const openOwner = (key, other = {}) =>
  navigate({ menu: "employees", owner: key, ...other });
function runTask(task) { menu.value = null; action("run", task.id); }
function toggleEnabled(task) { menu.value = null; action(task.enabled ? "disable" : "enable", task.id); }
function editTask(task) { menu.value = null; edit("edit_task", task); }
function deleteTask(task) { menu.value = null; edit("delete_task", task); }
</script>
<template>
  <template v-if="!owner || !employee(owner)">
    <div class="ap-heading">
      <h1>员工</h1>
      <div class="manage-actions"><span class="ap-muted">{{ employees.length }} 位员工</span>
        <button class="ap-btn ap-create" @click="edit('create_employee', {})">新增员工</button>
      </div>
    </div>
    <input v-if="employees.length" v-model="query" type="search" class="work-search" aria-label="搜索员工" placeholder="搜索员工姓名或职责" />
    <div class="ap-cards">
      <section v-for="{key, name, description} in directory" :key="key" class="ap-person">
        <div class="ap-personhead">
          <div class="ap-avatar">{{ name.slice(0, 1) }}</div>
          <div>
            <h2>{{ name }}</h2>
            <p v-if="description">{{ description }}</p>
          </div>
        </div>
        <div class="ap-current">
          <small>当前工作</small
          >{{
            count(owned(key), "running")
              ? count(owned(key), "running") + " 项执行中"
              : "暂无执行"
          }}
        </div>
        <div class="ap-counts">
          <span
            ><b>{{ count(owned(key), "running") }}</b
            >正在执行</span
          ><span
            ><b>{{ count(owned(key), "failed") }}</b
            >待跟进</span
          ><span
            ><b>{{ count(owned(key), "queued") }}</b
            >待执行</span
          >
          <span v-if="count(owned(key), 'inactive')"><b>{{ count(owned(key), "inactive") }}</b>未就绪</span>
        </div>
        <div v-if="yesterday(owned(key))" class="ap-follow">
          昨日未完成 {{ yesterday(owned(key)) }} 项<br /><button
            class="ap-link"
            @click="openOwner(key)"
          >
            查看 →
          </button>
        </div>
        <p v-else class="ap-muted" style="margin-bottom: 19px">
          {{ count(owned(key), "done") }} 项工作已完成。
        </p>
        <div class="ap-cardfoot">
          <div class="manage-actions"><button class="ap-link" @click="edit('edit_employee', employee(key))">编辑</button>
            <button class="ap-link remove" @click="edit('delete_employee', employee(key))">删除</button>
            <span class="ap-muted">{{ owned(key).length }} 项工作</span></div
          ><button class="ap-link" @click="openOwner(key)">查看工作 →</button>
        </div>
      </section>
      <div v-if="employees.length && !directory.length" class="ap-empty">没有找到匹配的员工 <button class="ap-link" @click="query = ''">清除搜索</button></div>
      <div v-if="!employees.length" class="ap-empty">点击「新增员工」建立第一个员工档案。</div>
    </div>
  </template>
  <template v-else>
    <div class="ap-back">
      <button class="ap-link" @click="navigate({ menu: 'employees' })">
        ← 员工列表
      </button>
    </div>
    <div class="ap-heading">
      <div class="ap-title">
        <div class="ap-avatar" aria-hidden="true">{{ employee(owner).name.slice(0, 1) }}</div>
        <div><h1>{{ employee(owner).name }}的任务</h1>
          <p>共 {{ owned(owner).length }} 项任务 · 已完成 {{ count(owned(owner), "done") }} 项</p>
        </div>
      </div>
      <div class="manage-actions">
        <button class="ap-btn ap-create" @click="edit('create_task', {employee_key: owner})">新增任务</button>
      </div>
    </div>
    <div class="ap-tasklist">
      <article v-for="t in visible" :key="t.id" class="ap-inlinetask" :data-task="t.id">
        <div class="ap-taskhead">
          <button class="ap-taskmain" :aria-expanded="openTasks.has(t.id)" @click="toggle(openTasks, t.id)">
            <span class="ap-taskname"><strong>{{ t.name }}</strong><small>任务 #{{ t.id }}</small></span>
            <span class="ap-taskstatus"><span :class="['ap-badge', taskStage(t)]">{{ taskLabel(t) }}</span></span>
            <span class="ap-taskattempt">{{ executionCount(state, t) }} 次执行</span>
            <span class="ap-taskcue">{{ openTasks.has(t.id) ? "收起" : "查看" }}</span>
          </button>
          <span class="ap-taskops" @click.stop>
            <button class="ap-link ap-menu-btn" :aria-expanded="menu === t.id" :disabled="busy"
                    @click="menu = menu === t.id ? null : t.id">操作</button>
            <span v-if="menu === t.id" class="ap-menu">
              <button v-if="t.handler" @click="runTask(t)">运行一次</button>
              <button v-if="t.handler" @click="toggleEnabled(t)">{{ t.enabled ? "停用" : "启用" }}</button>
              <button @click="editTask(t)">编辑任务</button>
              <button class="remove" @click="deleteTask(t)">删除任务</button>
            </span>
          </span>
        </div>
        <div v-if="openTasks.has(t.id)" class="ap-taskbody">
          <div v-if="!t.handler" class="draft-guide">
            <strong>运行前需要绑定执行函数</strong>
            <p>{{ state.handlers?.length ? '打开「编辑任务」，选择执行函数并保存。' : '当前服务还没有可选的执行函数。请先让平台维护者注册函数，再到「编辑任务」中绑定。' }}</p>
          </div>
          <TaskDetail
            v-if="t.handler || attempts(state, t).length ||
              state.requests.some(r => r.task_id === t.id && r.status === 'PENDING')"
            :task="t"
          />
        </div>
      </article>
      <div v-if="!visible.length" class="ap-empty">
        这位员工还没有任务，可点击「新增任务」创建。
      </div>
    </div>
  </template>
  <ManagerDialog v-if="editor" :action="editor.action" :record="editor.record" @saved="saved" @close="editor = null" />
</template>

<style scoped>
.manage-actions {display:flex; align-items:center; gap:12px; flex-wrap:wrap}
#agent-console-demo .ap-create {background:var(--ap-accent);color:var(--ap-panel);border-color:var(--ap-accent)}
#agent-console-demo .remove {color:var(--ap-red)}
.draft-guide {margin:12px 20px 16px; padding:14px 16px; background:var(--ap-soft); border-left:3px solid var(--ap-accent);border-radius:4px}
#agent-console-demo .draft-guide p {margin-top:4px;color:var(--ap-text);font-size:13px}
#agent-console-demo .ap-empty .ap-link {display:block;margin:8px auto 0}
#agent-console-demo .ap-taskname strong {font-size:15px;overflow-wrap:anywhere}
.ap-tasklist {display:grid;gap:14px}
.ap-tasklist .ap-inlinetask {background:var(--ap-panel);border:1px solid var(--ap-line);border-radius:9px}
#agent-console-demo .ap-taskmain[aria-expanded=true] {border-radius:9px 9px 0 0}
.ap-taskops {position:relative;display:flex;align-items:center;flex:none}
.ap-menu {position:absolute;right:0;top:100%;z-index:20;display:grid;gap:2px;min-width:136px;padding:6px;border:1px solid var(--ap-line);border-radius:8px;background:var(--ap-panel);box-shadow:0 8px 20px rgb(0 0 0 / 12%)}
.ap-menu button {padding:7px 10px;border:0;border-radius:5px;background:none;color:var(--ap-text);font:inherit;font-size:13px;text-align:left;cursor:pointer}
.ap-menu button:hover {background:var(--ap-soft)}
.ap-menu .remove {color:var(--ap-red)}
.ap-taskmeta {margin:0 0 8px;padding:0 20px;font-size:13px;color:var(--ap-muted)}
.ap-taskbody {padding:0 20px 16px}
</style>
