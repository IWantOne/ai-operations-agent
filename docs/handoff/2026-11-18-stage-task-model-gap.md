# 交接：员工阶段任务模型差距分析

- 当前状态：只读核对完成，未改代码／未重启／未动数据；差距报告见 [docs/employee-stage-task-model-gap.md](../employee-stage-task-model-gap.md)。
- 已改文件：仅新增本交接与差距报告，无代码改动。
- 未完成：process 任务未从任务层移除；`work_item` 无 `queue_seq`／RUNNING／批次表；重启续跑、同店串行、页面两阶段均未实现。
- 下一步：等你在 A（只改 process 泵）／B（整体重写队列与页面）／C（先数据与状态机）中选一个，再列「约束 → 断言 → 代码位置」对照表后动手。
- 待你决定：方案选择，以及是否允许停机做表结构迁移（`unified.sqlite3` 约 1 GB）。
