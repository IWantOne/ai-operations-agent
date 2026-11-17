"""媒体工具：解析 ffmpeg/ffprobe 并读取真实时长。

只认显式配置或项目自带的二进制，不自动下载、不猜安装路径。
安装：`deploy/install-ffmpeg.ps1`；临时覆盖：环境变量 `FFMPEG_PATH`。
"""
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
BUNDLED = ROOT / "deploy" / "bin" / "ffmpeg"


def _candidate(path):
    return str(path) if path and Path(path).is_file() else ""


def ffmpeg():
    env = os.environ.get("FFMPEG_PATH")
    for path in (env, BUNDLED / "ffmpeg.exe", shutil.which("ffmpeg")):
        found = _candidate(path)
        if found:
            return found
    raise RuntimeError("未找到 ffmpeg：请运行 deploy/install-ffmpeg.ps1，或设置 FFMPEG_PATH")


def ffprobe():
    ffmpeg_path = Path(ffmpeg())
    for path in (os.environ.get("FFPROBE_PATH"), ffmpeg_path.with_name("ffprobe.exe"),
                 ffmpeg_path.with_name("ffprobe"), shutil.which("ffprobe")):
        found = _candidate(path)
        if found:
            return found
    raise RuntimeError("未找到 ffprobe：请运行 deploy/install-ffmpeg.ps1，或设置 FFPROBE_PATH")


async def duration(ctx, path):
    """用 ffprobe 读真实时长；读不到就报错，不按文件名或回执猜。"""
    result = await ctx.script([ffprobe(), "-v", "error", "-show_entries", "format=duration",
                               "-of", "default=nw=1:nk=1", str(path)], timeout=60)
    text = str(result.get("stdout") or "").strip()
    try:
        seconds = float(text)
    except ValueError:
        raise RuntimeError(f"读不到时长：{Path(path).name}（{text[:120] or result.get('stderr')}）")
    if seconds <= 0:
        raise RuntimeError(f"时长无效：{Path(path).name}（{seconds}）")
    return seconds
