"""Log vocabulary v1. See docs/logging-spec.md; query metadata never replaces evidence."""
MODULES = {"system": "工作台系统", "execution": "任务执行", "runtime": "脚本运行",
           "tools": "工具调用", "resources": "窗口管理", "ziniao": "紫鸟连接"}
EVENT_TYPES = {"system": "系统运行", "settings": "配置变更", "task": "任务执行与控制",
               "schedule": "任务调度", "window": "窗口借还", "connection": "接口通信",
               "script": "脚本运行", "tool": "工具调用", "feedback": "差评处理",
               "video": "摄影需求", "claims": "收货短缺索赔", "fba": "FBA 成本", "custom": "未登记事件"}
PROVIDERS = {"ziniao": "紫鸟"}
LEVELS = {"INFO": "信息", "WARNING": "警告", "ERROR": "错误"}
SOURCE_MODULES = {"system_log": "system", "execution_log": "execution", "runtime_log": "runtime",
                  "tool_call_log": "tools", "resource_log": "resources"}
UNKNOWN_ACTIONS = ("INSPECT_FAILED", "OPEN_FAILED", "CLOSE_FAILED", "OWNERSHIP_CONFLICT")

# Each group: storage table, recording module, event type, external data provider, exact event labels.
GROUPS = [
    ("system_log", "system", "system", "", {
        "API_ERROR": "工作台接口异常", "EMPLOYEE_LOAD_FAILED": "员工加载失败"}),
    ("system_log", "system", "settings", "", {
        "framework_settings_saved": "保存并发与时限", "auto_settings_saved": "切换自动任务",
        "tool_settings_saved": "保存工具配置", "window_settings_saved": "保存窗口显示方式",
        "integration_settings_saved": "保存外部应用配置"}),
    ("execution_log", "execution", "schedule", "", {
        "PULL_FINISHED": "定时拉取结束"}),
    ("execution_log", "execution", "task", "", {
        "DETAIL_FINISHED": "明细结算完成", "DETAIL_REQUEUED": "明细未结算回队尾"}),
    ("execution_log", "execution", "feedback", "", {
        "feedback_synced": "差评同步完成", "feedback_sync_failed": "差评同步失败",
        "feedback_sync_skipped": "差评同步跳过", "feedback_processed": "差评处理完成",
        "feedback_reported": "差评结果回传完成", "feedback_report_failed": "差评结果回传失败"}),
    ("execution_log", "execution", "video", "", {
        "video_pulled": "摄影需求拉取完成", "video_reported": "成片回传批次完成",
        "video_delivered": "成片已回传", "video_delivery_failed": "成片回传失败",
        "video_marked_failed": "已写失败原因", "video_blocked": "成片回传待处理",
        "video_step": "生成步骤完成", "video_frame": "首帧进度",
        "video_failed": "生成步骤失败", "video_generated": "成片生成完成"}),
    ("execution_log", "execution", "claims", "", {
        "claim_synced": "索赔收件箱同步完成", "claim_checked": "索赔核验批次完成",
        "claim_verified": "索赔核验通过", "claim_adopted": "沿用亚马逊已有 Case",
        "claim_submitted": "索赔提交批次完成", "claim_opened": "索赔已开案",
        "claim_writeback": "Case 回填完成", "claim_writeback_failed": "Case 回填失败"}),
    ("execution_log", "execution", "fba", "", {
        "fba_audited": "FBA 成本核查完成", "fba_candidate_prepared": "FBA 成本候选已准备",
        "fba_pull_skipped": "FBA 拉取跳过已核站点",
        "fba_candidate_excluded": "FBA 候选被排除", "fba_batch_reserved": "FBA 提交批次已预留",
        "fba_batch_started": "FBA 提交批次已开始", "fba_batch_uploaded": "FBA 提交批次已上传",
        "fba_batch_verified": "FBA 提交批次已回读", "fba_batch_failed": "FBA 提交批次失败",
        "fba_readback_checked": "FBA 成本回查完成"}),
    ("resource_log", "resources", "window", "", {
        "FOREIGN_CLOSED": "关闭残留窗口", "WINDOW_GIVE_BACK_FAILED": "归还窗口失败",
        "RECLAIM_FAILED": "回收窗口失败"}),
    # 连接器事件：日志与异常共用 ConnectorCode，WebDriver 写这一组码。
    ("resource_log", "ziniao", "connection", "ziniao", {
        "CONNECTOR_RAW": "收到连接器原始返回", "CONNECTOR_ERROR": "连接器调用异常",
        "CONNECTOR_INTERRUPTED": "连接器调用中断", "WEBDRIVER_DISCOVERY_PROBE": "探测本机紫鸟接口"}),
    ("resource_log", "ziniao", "window", "ziniao", {
        "CONNECTOR_OPENED": "窗口已打开", "CONNECTOR_CLOSED": "窗口已关闭",
        "CONNECTOR_FOREIGN": "发现非工作台持有的窗口"}),
    ("runtime_log", "runtime", "script", "", {
        "script_output": "脚本输出", "script_start": "启动脚本", "script_managed": "脚本已纳入进程管理", "script_result": "脚本返回",
        "script_timeout": "脚本超时", "script_cancelled": "脚本取消", "script_error": "脚本异常", "script_stopped": "脚本已停止"}),
    ("tool_call_log", "tools", "tool", "", {
        "tool_start": "开始调用工具", "tool_error": "工具调用异常", "tool_result": "工具返回"}),
]
EVENTS = {}
for table, module, event_type, provider, labels in GROUPS:
    for action, label in labels.items():
        key = (table, action)
        if key in EVENTS:
            raise ValueError(f"Duplicate log event: {key}")
        EVENTS[key] = dict(module=module, event_type=event_type, provider=provider, event_label=label)


def sql_metadata(table, field):
    """Only static catalog values enter SQL; all user filters remain parameters."""
    quote = lambda value: "'" + value.replace("'", "''") + "'"
    default = {"module": quote(SOURCE_MODULES[table]), "event_type": "'custom'", "provider": "''", "event_label": "action"}[field]
    cases = " ".join(f"WHEN {quote(action)} THEN {quote(values[field])}"
                     for (source, action), values in EVENTS.items() if source == table)
    return f"CASE action {cases} ELSE {default} END"


def definitions():
    return dict(version=1, modules=MODULES, event_types=EVENT_TYPES, providers=PROVIDERS, levels=LEVELS)
