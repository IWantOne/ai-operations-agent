# 交接：索赔七态改造（方案 A）

- 当前状态：已按 A 实施——台账 `status` 只存 PRD 七态，`step` 单列处理阶段，批次状态取执行状态；离线校验两条均通过。
- 已改文件：`claims/`（rules/repository/check/submit/report/detail/sync/actions）、`api/server.py`（动作改由员工登记）、`queueing/service.py`（register_action）、`database/store.py`（旧库升级）、两套 `schema.sql`、`logs/catalog.py`、`employees/history.py`、`docs/porting-analysis.md`、`verification/claims_check.py`，新增 `verification/claims_migrate_check.py`。
- 未完成：8765 服务仍在跑旧代码，需重启一次才会执行迁移并生效；重启前 47 条台账不会变动。
- 下一步：重启后核对明细「状态/处理阶段」两列与七态汇总，并决定是否补亚马逊 Case 状态回查（`REIMBURSED / DENIED / CASE_CLOSED_NO_REPLY` 的事实来源）。
- 待你决定：何时重启工作台；是否同时把差评的 `feedback_case_run` 也改成执行状态（本次未动）。
