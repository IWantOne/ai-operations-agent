# 视频 Codex 错误显示

- 当前状态：38/39/40 显示「失败：codex有问题」，48/41「待重做」；服务已重启，无运行中任务。
- 已改文件：`backend/agent_platform/tools/codex.py`、`backend/agent_platform/employees/erp_video/detail.py`、`verification/codex_error_check.py`。
- 未完成：Codex 本身未恢复前，重跑仍会在分镜/首帧处停下；原始 stderr/退出码仍保留在 tool log。
- 下一步：Codex 恢复后，按 38/39/40、再 48/41 重跑；48/41 共用一条视频。
- 待你决定：是否把「codex有问题」设为不自动重试，避免继续堆失败执行。
