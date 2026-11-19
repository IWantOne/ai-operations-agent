"""生成前依赖检查：缺工具就停在原地，不先花钱再报错。

只检查本机可验证的前提；账号登录、平台权限这类只能在真实调用中确认的不在这里猜。
codex 可执行文件由「配置 → 工具」决定，当前 ctx.services 没有只读工具配置入口，
因此不在预检里解析 codex，首次调用 codex 失败会由框架按 Failed 结算（缺口见交接记录）。
"""
from pathlib import Path

from . import media

SCRIPTS = Path(__file__).resolve().parent / "scripts"
SCRIPT_FILES = ("video-platform-direct.py", "video-platform-clips.py", "creative_session_api.py")


class MissingDependency(RuntimeError):
    """本机依赖缺失；run 映射为 Failed，不自动重试。"""


def check(start):
    problems = []
    if start <= 4:
        for name in SCRIPT_FILES:
            if not (SCRIPTS / name).is_file():
                problems.append(f"缺少会话脚本：{name}")
    if start <= 5:
        try:
            media.ffmpeg()
            media.ffprobe()
        except Exception as exc:  # noqa: BLE001  # 依赖缺失是业务失败，不是临时故障
            problems.append(str(exc))
    return problems
