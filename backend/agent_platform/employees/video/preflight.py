"""生成前依赖检查：缺工具就停在原地，不先花钱再报错。

只检查本机可验证的前提；账号登录、平台权限这类只能在真实调用中确认的不在这里猜。
"""
from pathlib import Path

from . import media

SCRIPTS = Path(__file__).resolve().parent / "scripts"
SCRIPT_FILES = ("video-platform-direct.py", "video-platform-clips.py", "creative_session_api.py")


def check(manager, start):
    problems = []
    if start <= 2:
        from ...tools.codex import resolve_codex

        try:
            resolve_codex(manager.tool_settings.read().get("codex_command", ""))
        except Exception as exc:  # noqa: BLE001
            problems.append(str(exc))
    if start <= 4:
        browser = getattr(getattr(manager, "pool", None), "browser", None)
        if browser is None:
            problems.append("未配置紫鸟浏览器连接")
        for name in SCRIPT_FILES:
            if not (SCRIPTS / name).is_file():
                problems.append(f"缺少会话脚本：{name}")
    if start <= 5:
        try:
            media.ffmpeg()
            media.ffprobe()
        except Exception as exc:  # noqa: BLE001
            problems.append(str(exc))
    if problems:
        raise RuntimeError("生成前检查未通过：" + "；".join(problems))
