# framework 施工图纸（第 1 步：接口 + 验收测试）

依据：`docs/employee-stage-task-model.md`（定稿）、`docs/map-ideal.html`。
本文件定义 **接口签名和行为**；实现由 DeepSeek 按此施工，**不得增删接口、不得改签名**。
验收：`backend/tests/test_framework.py` 全部通过才算完成（测试本身不许改）。

---

## 0. 目录

```
backend/agent_platform/framework/
  results.py    结果与异常（唯一词表）
  queue.py      明细队列
  window.py     紫鸟窗口
  ctx.py        给员工的接口
  runner.py     主循环
  scheduler.py  定时调用 pull
```

依赖方向只允许：`runner → queue / window / ctx / results`，`ctx → results`，`scheduler → runner`。
`queue`、`window` 互不依赖；**员工代码只允许 import `framework.results` 和 `framework.ctx`**。

---

## 1. results.py —— 唯一词表

```python
@dataclass(frozen=True)
class Succeeded:   evidence: str = ""
@dataclass(frozen=True)
class Failed:      reason: str; evidence: str = ""
@dataclass(frozen=True)
class NeedsReview: reason: str; evidence: str = ""

Result = Succeeded | Failed | NeedsReview          # 只有这三种

class WindowNotReady(Exception): ...               # 窗口/登录没搞定 → 回队尾，不限次数
class Transient(Exception): ...                    # 临时故障 → 回队尾，最多 3 轮

def is_transient(exc: BaseException) -> bool:
    """固定清单：TimeoutError、ConnectionRefusedError/ResetError/AbortedError、
    ssl.SSLError（含 EOF）、HTTP 502/503/504（异常带 status 属性）。其余一律 False。"""
```

禁止：新增结果类型；在任何地方出现 `BLOCKED / WAITING / UNKNOWN`。

---

## 2. queue.py —— 明细队列（唯一状态写入口）

表：`detail_task`、`detail_run`（沿用现有表；补列 `window_waits`、`transient_rounds`、`next_at`、`dirty`）。
`dirty INTEGER NOT NULL DEFAULT 0`：RUNNING 期间 payload 被 notify 改过时置 1；finish 时若为 1，则清零并让明细回队尾。表结构写在 `queue.py` 的 `SCHEMA` 常量里（测试与迁移共用）。

批次状态：`RUNNING / SUCCEEDED / FAILED / NEEDS_REVIEW`（结果）+ `REQUEUED / INTERRUPTED`（不是结果，只留痕）。

**确认点继承（2026-11-18 补）**：
- 确认点存在批次上；新批次开始时，继承该明细**最近一个 checkpoint 非空的批次**。
- 回队尾（WINDOW / TRANSIENT）**不删除批次**，批次标 `REQUEUED`，保留 checkpoint。
- 中断（recover）批次标 `INTERRUPTED`，保留 checkpoint。人工重跑同样继承。
- 只有 `notify` 因 SUCCEEDED 且 payload 变化重新入队时，视为新一轮业务，从空确认点开始。
  实现：`detail_task.round_start_run_id` 记录本轮起点（新一轮时设为当时最新批次 id）；`_start` 只继承 `id > round_start_run_id` 的批次。`requeue` / `recover` / `rerun` 不移动这个边界。

**claim 遇到无效 sid**：`shop_of(sid)` 抛异常时，这一条**不建批次**，直接留在 QUEUED 并移到队尾，`reason` 写异常原文、`window_waits+1`（效果等同 WINDOW 回队尾）；继续领取后面的明细。不许让整次 claim 失败，也不许让已领到的明细悬在 RUNNING。

```python
class DetailQueue:
    def __init__(self, store, clock=time.time): ...

    def notify(self, employee: str, business_key: str, *, sid: str, payload: dict) -> int:
        """拉取通知。新建 → 进队尾；已存在：
           QUEUED/RUNNING → 只更新 payload，不重复入队（RUNNING 时标 dirty，跑完再入一次队尾）
           SUCCEEDED 且 payload 变化 → 回队尾
           FAILED / NEEDS_REVIEW → 只更新 payload，不自动重跑
           返回 detail_id。"""

    def claim(self, limit: int, shop_of: Callable[[str], str]) -> list[Claim]:
        """从队首取：全局 RUNNING ≤ limit；同一 shop 最多 1 条；跳过 next_at 未到的。
           取到即 QUEUED→RUNNING、attempts+1、新建 detail_run(RUNNING)。"""

    def finish(self, run_id: int, result: Result) -> None:
        """写批次和明细终态。只接受三种 Result。"""

    def requeue(self, run_id: int, *, kind: Literal["WINDOW", "TRANSIENT"], reason: str) -> None:
        """不是结果。批次删除或标 REQUEUED（不计结果），明细回队尾。
           WINDOW：window_waits+1，立即可再领。
           TRANSIENT：transient_rounds+1，next_at = now + [60, 300, 900][round-1]；
                      第 4 次调用 → 直接 finish(Failed('临时故障，已自动重试 3 轮：' + reason))。"""

    def rerun(self, detail_id: int) -> None:
        """人工重跑：仅 FAILED/NEEDS_REVIEW 可用；回队尾，计数清零，旧批次保留。"""

    def checkpoint(self, run_id: int, value: dict) -> None
    def checkpoint_of(self, detail_id: int) -> dict

    def recover(self) -> int:
        """启动时：所有 RUNNING → 批次标 INTERRUPTED（不是结果），明细回队首；返回条数。"""

    def snapshot(self, employee: str | None = None) -> dict:
        """页面用：queued / running / 最近结果，以及每条的 reason、window_waits、transient_rounds。"""
```

---

## 3. window.py —— 紫鸟窗口

沿用 `resources/pool.py` 的租约状态机（OPENING/ACTIVE/CLOSING/RETURNED/FAILED），对外只暴露：

```python
class WindowPool:
    def __init__(self, store, browser, *, capacity: int, resolve: Callable[[str], str],
                 lease_seconds: int, clock=time.time): ...
        # resolve：sid → shop_id（生产环境传 resources.directory.account_for 的包装）
    def shop_of(self, sid: str) -> str                      # sid → shop_id；失败抛 WindowNotReady
    async def borrow(self, run_id: int, sid: str) -> Lease   # 借不到/开不了/非工作台窗口 → 抛 WindowNotReady，不等待
    async def give_back(self, lease: Lease) -> None          # 关窗 + 核验；失败留 CLOSING，由 reclaim 处理
    async def reclaim(self) -> None                          # 定时：CLOSING 重试关窗、到期 ACTIVE 回收
    def status(self, lease_id: int) -> str                   # 租约当前状态（页面和测试用）

SCHEMA: str            # resource_info / resource_lease 建表语句，测试与迁移共用
Lease = dataclass(id: int, run_id: int, shop_id: str, window_ref: str, expires_at: float)
# give_back 失败：留 CLOSING 并**原样抛出**原异常（不吞）；该店铺在 RETURNED 前借用一律 WindowNotReady。

borrow 的判定顺序（2026-11-18 补）：
1. 开窗**前**先 `find_windows(shop_id)`：已有窗口且不是本子上 ACTIVE/CLOSING 租约的 → 视为残留窗口（2026-11-18 用户确认：系统里没有人工开窗，残留都来自 AI 工具），**逐个关闭并核验**，每个写一条 `FOREIGN_CLOSED` 日志（shop_id、window_ref、时间）；全部确认关闭后继续正常借窗。关闭或核验失败 → 不建租约，抛 `WindowNotReady("店铺 X 残留窗口关闭失败：原因")`。
2. 开窗失败：再 `find_windows` 一次。确认没有窗口 → 租约 FAILED、释放容量；有窗口或查询失败 → 租约 CLOSING 交 reclaim。两种都抛 `WindowNotReady`，消息含原异常。
3. 开窗期间被取消（`CancelledError`）：结果未知，租约转 CLOSING 交 reclaim，然后**原样重新抛出** `CancelledError`。
4. `reclaim` 只关本子上租约对应的窗口；逐个处理，单个失败写回 CLOSING + 原因，全部处理完后抛出第一个原异常。
5. 对已 RETURNED/FAILED 的租约 `give_back` 幂等返回。
6. **认领（2026-11-18 用户确认方案 B）**：租约 `window_ref` 为空、且该店铺 `resource_info` 为 CLOSING 时，`find_windows` 只返回 1 个窗口 → 认领为本租约的窗口，关闭并核验；返回多个仍报"请人工处理"。`_reject_foreign` 按同一规则，不把它算作非工作台窗口。
```

禁止：任何 `while ...: sleep` 等待窗口；吞掉 give_back 的异常。

---

## 4. ctx.py —— 员工唯一能用的接口

```python
class Ctx:
    item: Item                          # 当前明细（pull 时为 None）
    shop_id: str | None                 # 当前窗口；块外为 None
    async def browser(self, action: str, **params) -> Any      # 调 tools/browser.*
    async def call(self, fn, *args, readonly: bool, **kw) -> Any
        # readonly=True：is_transient 的异常当场重试 3 次（2s/5s/15s），仍失败抛 Transient
        # readonly=False：不重试，原样抛出
    async def tool(self, name: str, *, readonly: bool, **params) -> Any
        # 调 tools/ 注册的任意工具（codex、api.request、mcp.*、amazon.*）；
        # browser.* 自动带上当前窗口的 shop_id；readonly=True 走与 call 相同的重试
    async def script(self, argv: list[str], **options) -> Any
        # 通过 runtime 执行受管脚本；没注入 script 回调时抛 RuntimeError
    @property
    def services(self) -> SimpleNamespace
        # 只读：store = 业务库，connections = 外部连接配置；另含 timing（TimingSettings）与
        # integrations（IntegrationSettings）；员工用它读写自己的业务表
    @asynccontextmanager
    async def window(self) -> AsyncIterator[str]
        # 按步骤借窗：块内 shop_id / browser / debug_port 可用，块结束立即归还
    async def debug_port(self) -> int   # 当前窗口的调试端口（摄影脚本用）
    def log(self, action: str, content: dict) -> None
    def save_progress(self, value: dict) -> None               # 确认点
    @property
    def progress(self) -> dict
    def mark_submitted(self) -> None
    @classmethod
    def for_test(cls, *, sleep, tool=None, script=None, services=None, shop_id=None,
                 progress=None, borrow=None, give_back=None, debug_port=None,
                 already_borrowed=False) -> "Ctx"   # 仅测试用
```

员工拿不到 `store`、`queue` 和窗口池对象；业务数据只能从 `services.store` 走自己的 repository。

借窗规则（2026-11-18 用户确认，摄影需要）：

- runner 注入 `borrow / give_back` 回调；借不到或借窗超时抛 `WindowNotReady`，runner 照常回队尾，
  已存的确认点保留，下次从该步继续。
- 块内 `ctx.shop_id` 可用、`ctx.browser` 可用、`ctx.debug_port()` 可用；块外 `ctx.shop_id` 为 None。
- 块内再嵌套 `ctx.window()` 抛 `RuntimeError`。
- `needs_window=true` 的员工（runner 已整段借好）调用 `ctx.window()` 时直接返回现有 shop_id，不重复借。
- 块内异常（含取消）照样归还窗口；`give_back` 失败只记日志，不改变已定的结果。

验收：`tests/test_ctx.py` 的 C01–C21，其中任务 05 新增 C15（脚本转发 / 无回调报错）、
C16（工具转发 + `browser.*` 带 shop_id + 只读重试）、C17（services 注入）、
C18（块内借、块后还、禁止嵌套）、C19（借不到抛 WindowNotReady）、
C20（已借好不重复借）、C21（块外 debug_port 报错）；runner 侧见 R19/R19b。

---

## 5. runner.py —— 主循环（≈150 行）

```python
class Runner:
    def __init__(self, queue, windows, employees: dict[str, Employee], settings): ...
    async def tick(self) -> None:
        claims = queue.claim(settings.concurrency, windows.shop_of)
        for c in claims: spawn(self._run_one(c))

    async def _run_one(self, c):
        try:
            lease = await windows.borrow(c.run_id, c.sid) if emp.needs_window else None
            result = await wait_for(emp.run(c.item, ctx),
                                    emp.detail_timeout or settings.detail_timeout)
            queue.finish(c.run_id, result)
        except WindowNotReady as e:  queue.requeue(c.run_id, kind="WINDOW", reason=str(e))
        except Transient as e:       queue.requeue(c.run_id, kind="TRANSIENT", reason=str(e))
        except Exception as e:
            queue.finish(c.run_id, NeedsReview(...) if ctx.submitted else Failed(f"{type(e).__name__}: {e}"))
        finally:
            if lease: await windows.give_back(lease)   # 异常写日志并留 CLOSING，不吞
    async def pull(self, employee) -> Result          # 拉取：不重试；逐条 queue.notify；立即结束
```

超时：`wait_for` 超时 → 未 `mark_submitted` 记 Failed("超时")，已提交记 NeedsReview。
员工可在 manifest 用可选字段 `detail_timeout_seconds`（正整数）覆盖全局明细超时；实际超时取 `employee.detail_timeout or detail_timeout`，超时原因里的秒数写实际使用的值。启动时逐个员工校验 `实际明细超时 + borrow_timeout < lease_seconds`，全局默认值同样校验；不满足抛 ValueError，报错写明员工 key 和各自数值。

---

## 6. 员工契约

> **§5 任务 04 定稿（2026-11-18，覆盖上方 §5 草稿）**
>
> **results.py 新增**：`@dataclass(frozen=True) class Item: business_key: str; sid: str; payload: dict`
>
> **queue.py 改动**：`Claim` 增加 `employee: str`；`rerun` 从继承的确认点中去掉 `_submitted`（人工已核对，允许再次提交）。
>
> **runner.py**
> ```python
> @dataclass(frozen=True)
> class Employee: key: str; pull: Callable; run: Callable; needs_window: bool = True;
>                 detail_timeout: float | None = None   # 来自 manifest 可选字段 detail_timeout_seconds
>
> class Runner:
>     def __init__(self, queue, windows, employees: dict[str, Employee], *, concurrency: int,
>                  detail_timeout: float, borrow_timeout: float, lease_seconds: float,
>                  pull_timeout: float, tool=None, log=None, sleep=asyncio.sleep)
>         # 逐个员工：(detail_timeout or 全局 detail_timeout) + borrow_timeout >= lease_seconds
>         # → ValueError，报错含员工 key 和各自数值；全局默认值本身也照此校验
>     async def tick(self) -> list[asyncio.Task]   # claim 一拍并 spawn，返回本拍新建的任务
>     async def drain(self) -> None                # 等所有在跑任务结束（测试与停机用）
>     async def pull(self, key: str) -> Result     # 拉取；不重试；同一员工不重叠
> ```
> 单条明细的处理顺序：
> 1. `progress = queue.checkpoint_of(detail_id)`；含 `_submitted` → 直接 `finish(NeedsReview("上次已提交，结果未确认，请人工核对"))`，不调用 run、不借窗。
> 2. `needs_window` 时 `wait_for(windows.borrow(run_id, sid), borrow_timeout)`；超时按 `WindowNotReady("借窗超时 N 秒")` 处理。
> 3. 构造 `Ctx(item=Item, shop_id=lease.shop_id|None, tool, log_writer, checkpoint=lambda v: queue.checkpoint(run_id, v), progress=progress, sleep)`。
> 4. `wait_for(emp.run(item, ctx), emp.detail_timeout or detail_timeout)`。
> 5. 结算：
>
> | 情况 | 未提交 | 已提交（ctx.submitted） |
> |---|---|---|
> | 返回三种结果之一 | `finish(结果)` | `finish(结果)` |
> | 返回其他值 | `Failed("run 返回值不是三种结果：类型")` | 同左 |
> | `WindowNotReady` | `requeue(WINDOW)` | `NeedsReview` |
> | `Transient` | `requeue(TRANSIENT)` | `NeedsReview` |
> | 超时 | `Failed("明细超时 N 秒")`（N 为实际使用的员工级或全局超时） | `NeedsReview` |
> | 其他异常 | `Failed("类型: 消息")` | `NeedsReview` |
> | `CancelledError`（停机） | 不结算，留 RUNNING 给 recover，原样抛出 | 同左 |
>
> 6. `finally`：有租约就 `give_back`。失败**不改变明细结果**（window.py 已把原因记在租约上并留 CLOSING），runner 记 `WINDOW_GIVE_BACK_FAILED` 日志。这是唯一允许"捕获后记日志不抛出"的位置。
>
> 日志动作（在 `logs/catalog.py` 登记）：`DETAIL_FINISHED`、`DETAIL_REQUEUED`、`WINDOW_GIVE_BACK_FAILED`、`PULL_FINISHED`、`FOREIGN_CLOSED`。
>
> **拉取**：`pull(key)` 用 `Ctx(item=None, shop_id=None, tool, log_writer)` 调 `emp.pull(ctx)`，超时 `pull_timeout`；返回 `list[Item]`，逐条 `queue.notify`；结果 `Succeeded(evidence="N 条")`。异常或超时 → `Failed(原因)`，不重试。同一员工上一次拉取未结束 → 直接返回 `Failed("上一次拉取尚未结束，本次跳过")`。
>
> **§5a scheduler.py**
> ```python
> SCHEMA  # pull_run(id, employee_key, started_at, finished_at, status, reason, evidence)
> class Scheduler:
>     def __init__(self, store, runner, crons: dict[str, str], *, clock=time.time)
>     enabled: bool = True          # 自动任务总开关
>     async def tick(self) -> list[str]   # 本拍触发了哪些员工
>     def last(self, key) -> dict | None  # 最近一次 pull_run
> ```
> - 用 `agent_platform.scheduler.cron` 的 `parse / next_after`（纯函数，允许依赖）。
> - 每个员工记一个"上次检查时间"，启动时为当前时间（启动不补跑）。
> - 到点只拉一次；停机期间错过多个时刻，恢复后也只拉一次，不集中补跑。
> - `enabled=False` 时不触发，但推进"上次检查时间"，重新开启后不补跑停用期间的时刻。
> - 每次触发写一行 `pull_run`。


```
employees/<key>/
  manifest.json   {"key": "...", "name": "...", "cron": "*/30 * * * *", "needs_window": true,
                   "detail_timeout_seconds": 7200}  # 可选，正整数；缺省用全局 detail_timeout_seconds
  pull.py         async def pull(ctx) -> list[Item]           # Item(business_key, sid, payload)
  run.py          async def run(item, ctx) -> Result
  steps/          可选
```

---

## 7. 验收测试清单（backend/tests/test_framework.py）

| # | 断言 | 对应规则 |
|---|---|---|
| T01 | 同时 RUNNING ≤ 5 | §4-6 |
| T02 | 同一店铺同时最多 1 条，不同店铺并行 | §4-6 |
| T03 | notify 已在队列/运行中的明细不重复入队 | §4-5 |
| T04 | RUNNING 中 payload 变化 → 跑完后再入一次队尾 | 补充 |
| T05 | FAILED/NEEDS_REVIEW 被 notify 不自动重跑 | §4-9 |
| T06 | WindowNotReady → 回队尾，不产生结果，window_waits+1，名额立即释放 | §4-7 |
| T07 | Transient → 回队尾，next_at 递增 60/300/900；第 4 次记 Failed 且原因含"已自动重试" | §4-15 |
| T08 | ctx.call(readonly=True) 遇超时当场重试 3 次后成功则无感知 | §4-15 |
| T09 | ctx.call(readonly=False) 不重试 | §4-16 |
| T10 | mark_submitted 后异常/超时 → NeedsReview | §4-16 |
| T11 | 普通异常 → Failed，原因含异常类型 | §8 |
| T12 | 结果只能是三种；finish 传其他类型抛 TypeError | §4-8 |
| T13 | rerun 仅对 FAILED/NEEDS_REVIEW 生效；新批次，旧批次保留 | §4-9 |
| T14 | recover：RUNNING 回队首，checkpoint 保留 | §4-10 |
| T15 | 拉取失败不重试、不影响已有队列 | §4-13 |
| T16 | 员工代码不 import framework.queue/window/store（静态检查） | 边界 |
| T17 | 每个员工目录有 pull/run 且签名正确（冒烟） | 边界 |
| T18 | 全仓库无 `except ...: pass`（静态检查） | ai-rules §6 |
