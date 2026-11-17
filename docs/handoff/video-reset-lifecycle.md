# 视频未开始重置生命周期

- 当前状态：重置逻辑已改，定向校验 `verification/video_reset_check.py` 通过；未部署，服务仍跑旧代码。
- 已改文件：`erp_video/pull.py`、`erp_video/repository.py`、`workqueue/repository.py`、`workqueue/__init__.py`、`video/artifacts.py`、`video/pipeline.py`、`video/repository.py`、`video/reset.py`、`verification/erp_video_check.py`、`verification/video_reset_check.py`。
- 未完成：完整 `erp_video_check` 被 `employees/claims/check.py` 的非打印字符阻断（该文件未跟踪、非本改动引入）；未重启、未动线上数据库。
- 下一步：修复/恢复 `claims/check.py`，跑 erp/video/window 三套校验，再重启并触发一次拉取，确认 FAILED/BLOCKED/DELIVERED 全部重置为 PENDING 且旧素材清空。
- 待你决定：`claims/check.py` 由谁修；此前 `directory.py`/`store-bindings.json` 的未提交改动是否保留。
