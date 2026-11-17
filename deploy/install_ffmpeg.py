"""下载并解压 ffmpeg/ffprobe 到 deploy/bin/ffmpeg。

只取官方 essentials 包里的两个可执行文件，不安装到系统 PATH。
用法：python deploy/install_ffmpeg.py
"""
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "deploy" / "bin" / "ffmpeg"
ARCHIVE = ROOT / "deploy" / "bin" / "ffmpeg-release-essentials.zip"
URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
WANTED = ("ffmpeg.exe", "ffprobe.exe")


def installed():
    return all((BIN / name).is_file() for name in WANTED)


def main():
    if installed():
        print(f"ffmpeg 已存在：{BIN}")
        return 0
    BIN.mkdir(parents=True, exist_ok=True)
    print(f"下载 {URL}")
    with urllib.request.urlopen(URL, timeout=60) as response, ARCHIVE.open("wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = response.read(1024 * 512)
            if not chunk:
                break
            handle.write(chunk)
            done += len(chunk)
            if total and done % (25 * 1024 * 1024) < 1024 * 512:
                print(f"  {done / 1048576:.0f}/{total / 1048576:.0f} MB", flush=True)
    with zipfile.ZipFile(ARCHIVE) as archive:
        for member in archive.namelist():
            name = Path(member).name
            if name not in WANTED:
                continue
            with archive.open(member) as source, (BIN / name).open("wb") as target:
                shutil.copyfileobj(source, target)
    ARCHIVE.unlink(missing_ok=True)
    missing = [name for name in WANTED if not (BIN / name).is_file()]
    if missing:
        print(f"安装不完整：{missing}", file=sys.stderr)
        return 1
    print(f"ffmpeg 已安装：{BIN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
