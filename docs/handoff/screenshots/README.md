# 任务 10 截图

数据来自 `frontend/src/dev/mockState.js`（假数据），页面用 `?mock=1` 加载；Vite 开发服务器热更新，未执行构建。

| 文件 | 页面 |
|---|---|
| `overview.png` | `http://127.0.0.1:5173/?mock=1` |
| `employees.png` | `http://127.0.0.1:5173/?mock=1&menu=employees&owner=erp_video` |
| `resources.png` | `http://127.0.0.1:5173/?mock=1&menu=resources` |
| `employees-after-rerun.png` | 员工页点击第一条“重跑”后的结果 |

重跑验证：页面上有 2 个“重跑”按钮；点击后 `ERP-2026-118` 从“失败 / 需人工”表消失，进入待跑队列，状态“待跑”，原因“人工重跑，已放回队尾”，计数 3/2/1 清零为 0/0/0。
