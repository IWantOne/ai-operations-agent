"""离线校验紫鸟窗口边界：员工代码不得私自创建、关闭或绕过资源层接入窗口。

规则见 AGENTS.md「紫鸟窗口：唯一入口，禁止私自创建」。
用法：python verification/window_boundary_check.py
"""
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
EMPLOYEES = ROOT / "backend" / "agent_platform" / "employees"
SUFFIXES = {".py", ".cjs", ".js", ".ps1", ".cmd", ".bat", ".mjs"}

FORBIDDEN = (
    "store open",
    "startbrowser",
    "stopbrowser",
    "webdriver",
    "browser.open(",
    "ziniao-cli store",
    "ziniao-cli page",
)
# 把领星 sid 直接当紫鸟 store-id 传给 CLI，等于绕过 resources 的解析与租约。
SID_AS_STORE = re.compile(r"--store-id[\s\S]{0,160}?\[[\"']sid[\"']\]")
# 机器路径和直接 page 命令都是绕过连接器与配置的证据；受管摄影脚本例外。
USER_PATH = re.compile(r"[A-Za-z]:[\\/]Users[\\/]", re.I)
# 浏览器自己开页/自建 CDP，不得出现在员工目录；页面桥只允许走框架工具。
BROWSER_BYPASS = re.compile(r"connectovercdp|playwright|chromium\.launch|newpage\(", re.I)
# 窗口只能由执行上下文申请；员工直接导入紫鸟连接器也说明它在自己连窗口。
CONNECTOR_IMPORT = re.compile(r"from\s+\.\.\.connectors(?:\.|\s+import\s+)(?:connections)|"
                              r"import\s+.*connectors\.(?:connections)")


def scan():
    problems = []
    for path in sorted(EMPLOYEES.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        lowered = text.lower()
        for phrase in FORBIDDEN:
            if phrase in lowered:
                problems.append(f"{path.relative_to(ROOT)}: 出现禁止的窗口/页面操作「{phrase}」")
        for match in SID_AS_STORE.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            problems.append(f"{path.relative_to(ROOT)}:{line}: 把 sid 当 store-id 传给紫鸟 CLI")
        if USER_PATH.search(text):
            problems.append(f"{path.relative_to(ROOT)}: 出现写死的用户机器路径")
        if BROWSER_BYPASS.search(text):
            problems.append(f"{path.relative_to(ROOT)}: 自己开页/CDP，应走 page_bridge 或 browser 工具")
        if CONNECTOR_IMPORT.search(text):
            problems.append(f"{path.relative_to(ROOT)}: 员工直接导入 connectors，绕过 resources")
    # 摄影链路只允许在 pipeline.py 申请一次窗口。
    video = EMPLOYEES / "erp_video" / "video"
    for path in sorted(video.rglob("*.py")):
        if path.name == "pipeline.py":
            continue
        if "window_for(" in path.read_text(encoding="utf-8", errors="replace"):
            problems.append(f"{path.relative_to(ROOT)}: 只在 pipeline.py 申请窗口，步骤不得重复申请")
    return problems


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    problems = scan()
    if problems:
        print("窗口边界校验失败：")
        for problem in problems:
            print(" -", problem)
        sys.exit(1)
    print("窗口边界校验通过：员工未私自创建窗口或开页，sid 未直接当紫鸟 store-id 使用")


if __name__ == "__main__":
    main()
