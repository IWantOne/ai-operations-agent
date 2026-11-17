# sid → browserId：只查库，不读配置（2026-11-17）

## 当前状态

- 运行时只有一条转换：`sid` 查 `store_binding.browser_id`；负数 `sid` 可以直接绑在这张表里（沃尔玛这类没有领星 sid 的店铺），也可以经 `sid_link` 换成正数 `sid` 再查；结果必须在 `store_info` 里，否则报错等人重绑。
- 数据：`store_binding` 560 行、`sid_link` 543 行。负数 `sid` 565 个里 **554 个可解析**；剩下 11 个是 10 个已禁用站点（WeiWei/MW/JinYun/HM 的 SA/AE/BR/JP）+ `-900012 WM12-WeiWei`（紫鸟里没有这个账号）。
- 已删：`deploy/store-bindings.json`、`resources/import_mapping.py`、`store_mapping` 表、22 行 `browser_id` 为空的脏行。
- `verification/claims_check.py` 通过。**服务未重启，改动尚未生效。**

## 已改文件

- `backend/agent_platform/resources/directory.py`：`sid → browserId` 两步查表；负数先查直绑、再走 `sid_link`。
- `database/sqlite/schema.sql`、`database/postgresql/schema.sql`：删 `store_mapping`，补 `store_binding`、`sid_link`。
- `backend/agent_platform/database/store.py`：`TABLES` 同步。
- `AGENTS.md`：绑定只存库、不读外部配置。
- 新增 `deploy/link_negative_sids.py`：按店铺名补 `sid_link`（默认预览，`--apply` 写入）。
- 数据来源：桌面 `biz_store.sql`（只读，未进项目），筛 `source_type=LINGXING` 的 `seller_name`。

## 未完成

- 服务重启后新解析才生效。
- 20 个已绑定的 sid 之外的品牌账号仍无绑定（`store_binding` 覆盖 41 个账号，紫鸟共 75 个；其余多半是邮箱账号）。
- 领星 MCP Key 失效（业务码 102），`get_my_sids` 取不到全量店铺目录。

## 下一步

1. 重启服务（`deploy/start.ps1` 走 `/api/action` shutdown 收尾再起）。
2. 需要时重新导出 `biz_store.sql`，跑 `python deploy/link_negative_sids.py --apply` 补新增站点的负数 sid。

## 待你决定

- `-900012 WM12-WeiWei` 要不要在紫鸟建账号后绑定；10 个禁用站点是否永久留空。
- 邮箱类紫鸟账号（11 个）不使用页面，不需要绑定。
