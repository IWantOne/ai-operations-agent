import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.employees.fba import page

snippets = {
    "report": page.REPORT.replace("__INPUT__", json.dumps(
        {"marketplaceId": "1", "merchantId": "m", "language": "zh_CN"})),
    "stage": page.STAGE.replace("__KEY__", json.dumps("k")).replace("__OFFSET__", "0").replace(
        "__CHUNK__", json.dumps("x")),
    "upload": page.UPLOAD.replace("__INPUT__", json.dumps(
        {"key": "k", "encoded": 1, "bytes": 1, "sha256": "h", "marketplaceId": "1",
         "merchantId": "m", "batchId": "b"})),
    "readback": page.READBACK.replace("__INPUT__", json.dumps(
        {"marketplaceId": "1", "merchantId": "m", "fnskus": ["f"], "maxPages": 2})),
}
folder = ROOT / ".tmp-probe" / "fba-js"
folder.mkdir(parents=True, exist_ok=True)
bad = []
for name, text in snippets.items():
    path = folder / f"{name}.js"
    path.write_text(text, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
    if result.returncode:
        bad.append((name, result.stderr[:300]))
print("页面脚本语法：", "全部通过" if not bad else bad)
sys.exit(1 if bad else 0)
