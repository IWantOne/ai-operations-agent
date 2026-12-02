# FBA 明细稳定键 + 每日重开（2026-12-02）

- 当前状态：代码已实现；**清理已于 2026-12-02 17:35 对线上库执行**（不停服），旧格式 3958 条明细 + 18388 条批次已删；服务仍在跑旧代码，未 commit/push/deploy。
- 已改文件：`employees/fba/pull.py`（business_key 去日期、按 `fba_cost_audit_day` 跳过）、`employees/fba/run.py`（终态写核价日期）、`employees/fba/repository.py`（today/audit_days/mark_audited）、`database/{sqlite,postgresql}/schema.sql`（新表）、`database/store.py`（TABLES）、`logs/catalog.py`（`fba_pull_skipped`）、`tests/employees/test_fba.py`、`verification/fba_cleanup_legacy_details.py`（新脚本）。
- 未完成：新代码还没部署/重启；`fba_cost_audit_day` 表要等重启时由 schema 建出；第一次新 key pull 未跑。
- 下一步：部署并重启 → 触发/等下一次 pull → 预期重建约 543 条 `audit:{账号}:{站点}` 明细。
- 待你决定：无（失败站点不每日重发、SUCCEEDED 一起删，均已按你的确认保留现状）。

## 1. 行为变化

| 项 | 改前 | 改后 |
| --- | --- | --- |
| business_key | `audit:{账号}:{站点}:{日期}` | `audit:{账号}:{站点}` |
| 同一账号站点 | 每天一行，失败行永久堆积 | 永远一行 |
| 今日已核 | 无判断，重复生成 | `fba_cost_audit_day` 命中今天 → 不生成 |
| 跨天重开 | 靠新日期 key 自然新建 | 上次成功 → 下一次 pull 用新的 `payload.audit_day` 走 notify 现有“成功+数据变化→重新入队” |
| 上次失败/需人工 | 次日新 key 再跑一次 | 跳过，等人工重跑（框架 T05：失败/需人工不自动重跑） |
| payload | `{kind, marketplace}` | `{kind, account, marketplace, audit_day}` |

`account` 是紫鸟 `browser_id`，`audit_day` 是北京时间日期；`run` 只把 `account/marketplace` 用于写台账，`audit_day` 只作为跨天重开的数据变化信号。

## 2. 代码改动

- `employees/fba/pull.py`
  - `payload_for(account, marketplace, day)` 增加 `account` / `audit_day`。
  - `_skip(done, day)`：`audited_on == 今天` 或 `result != SUCCEEDED` 时不生成 Item。
  - `pull()` 用 `repository.audit_days()` 一次读出全部账号站点；跳过数 > 0 时记 `fba_pull_skipped`。
- `employees/fba/run.py`
  - 原 `run` 主体拆成 `_audit(item, ctx, marketplace)`，只负责核价并返回终态。
  - `run` 校验 `kind/marketplace/account` 后执行 `_audit`，只有拿到终态结果才 `repository.mark_audited(...)`；`WindowNotReady`/`Transient` 抛出时不写，今天还能再跑。
- `employees/fba/repository.py`
  - `today()`（北京时间）、`audit_days(store)`、`mark_audited(store, account, marketplace, day, result)`；`SHANGHAI` 从 pull 移到这里。
- `database/sqlite/schema.sql`、`database/postgresql/schema.sql`
  - 新表 `fba_cost_audit_day(id, account, marketplace, audited_on, result, updated_at, UNIQUE(account, marketplace))`。
- `database/store.py`：`TABLES` 增加 `fba_cost_audit_day`。
- `logs/catalog.py`：登记 `fba_pull_skipped`。
- `verification/fba_cleanup_legacy_details.py`：一次性清理脚本（dry-run 默认，`--apply` 删除）。

## 3. 清理 SQL 影响范围

匹配：`employee_key='fba' AND business_key GLOB 'audit:*:????-??-??'`（同时覆盖
`audit:{账号}:{站点}:{日期}` 与更早的 `audit:{账号}:{日期}`）。

2026-12-02 16:20 dry-run / 17:35 实际执行（线上 `database/sqlite/unified.sqlite3`，不停服）：

```
明细 3958 条、批次 18388 条
  SUCCEEDED 2355 / FAILED 899 / NEEDS_REVIEW 703 / QUEUED 1
执行时 RUNNING 转 INTERRUPTED 0 条
样例 audit:26813524157477:2026-11-19
```

脚本执行的三条语句（同一事务）：

```sql
UPDATE detail_task SET status='INTERRUPTED', shop_id='', updated_at=?
 WHERE employee_key='fba' AND business_key GLOB 'audit:*:????-??-??' AND status='RUNNING';
DELETE FROM detail_run WHERE detail_task_id IN (
  SELECT id FROM detail_task
  WHERE employee_key='fba' AND business_key GLOB 'audit:*:????-??-??');
DELETE FROM detail_task
 WHERE employee_key='fba' AND business_key GLOB 'audit:*:????-??-??';
```

- 只影响 `employee_key='fba'` 的旧格式行；claims / erp_video / feedback 不动。
- `detail_run` 只删这些明细的批次（18,388 条）；不会留孤儿批次。
- 不需要停服：删除在同一事务里完成；事务内先把这批里仍是 RUNNING 的明细转 INTERRUPTED 再删。
- 新键 `audit:{账号}:{站点}` 结尾是站点码，不会被该 GLOB 命中。
- 清空后下一次 pull 会为全部账号站点重建稳定键明细；`fba_cost_audit_day` 为空时全部生成。

## 4. 验证记录（语法级 + pytest + 只读核对；未构建、未重启服务）

- `python -m py_compile` 改动的 7 个 py 文件：通过。
- `python -m compileall -q backend/agent_platform/employees/fba verification/fba_cleanup_legacy_details.py`：通过。
- `cd backend && python -m pytest tests/employees/test_fba.py -q -k "not price"`：**51 passed**。
- `cd backend && python -m pytest tests/employees/test_fba.py -q -k "pull or records_audit or readback_mismatch or window_not_ready or daily_reopen"`：**14 passed**。
- 全文件：62 passed / 11 failed；11 条全部是既有问题——`price.py` 已迁智易飞，测试仍调用 `lingxing_candidate` / `_lingxing_client`，与本次改动无关。
- `python verification/fba_cleanup_legacy_details.py`（dry-run）：正常输出计数，未写库。
- `python verification/site_table_duplication_check.py`：通过。
- `python verification/framework_entry_check.py`：3 条既有告警（`fba/price.py:96` ERP code 判断、EV-07、EV-11 两条过期 BASELINE），无新增命中。
- `python verification/fba_rules_check.py`：既有失败，同样卡在 `price.lingxing_candidate`，与本次无关。

## 5. 测试入口

```powershell
cd backend
python -m pytest tests/employees/test_fba.py -q -k "not price"        # 本次相关 51 条
python -m pytest tests/employees/test_fba.py -q -k "pull or records_audit or readback_mismatch or window_not_ready or daily_reopen"
python -m pytest tests/employees/test_fba.py -q                      # 全文件（含 11 条既有 price 失败）

cd ..
python verification/fba_cleanup_legacy_details.py                    # 清理 dry-run
python verification/fba_cleanup_legacy_details.py --apply            # 不停服执行（事务内先转 INTERRUPTED 再删）
```

## 6. 新增回归用例

- `test_pull_skips_site_audited_today`：今天已核（FAILED 也跳过）不生成，记 `fba_pull_skipped`。
- `test_pull_skips_failed_site_until_manual_rerun`：上次 FAILED 不重发。
- `test_pull_reopens_site_after_successful_day`：上次成功 → 稳定 key + 今天 `audit_day`。
- `test_daily_reopen_uses_existing_notify`：跨天重开只靠现有 `notify`（成功 + 新 payload → 回队），不新增框架方法。
- `test_run_submits_and_reads_back`：成功后 `fba_cost_audit_day.result=SUCCEEDED`。
- `test_run_readback_mismatch_is_needs_review`：需人工也写台账（result=NEEDS_REVIEW）。
- `test_run_window_not_ready_does_not_record_audit_day`：借窗未就绪不写，当天可再跑。

## 7. 清理执行记录（2026-12-02 17:35）

```
已删除明细 3958 条、批次 18388 条；其中 RUNNING 先转 INTERRUPTED 0 条。
```

删除后只读核对：

| 检查 | 结果 |
| --- | --- |
| fba `detail_task` | 0 条 |
| 其他员工明细 | claims 159、claims_followup 129、erp_video 6、feedback 86（清理时点，未受影响） |
| `detail_run` 总数 | 2025，孤儿 0 |
| `fba_cost_audit_day` | 尚不存在（等重启时由 schema 建） |

删除前清单留档：`docs/handoff/2026-12-02-fba-legacy-details-deleted.csv`（id / business_key / status / sid / updated_at）。

## 8. 结论与待办

- 失败站点不每天重发 Item：按你的确认保留现状（框架：失败/需人工不自动重跑）。
- 清理包含 SUCCEEDED：按你的确认全删。
- 现在线上 FBA 明细为 0；**当前进程仍是旧代码**，部署重启前若触发 pull 还会生成旧 key。重启后 `fba_cost_audit_day` 建表，第一次 pull 会一次性重建约 543 条 `audit:{账号}:{站点}`。
