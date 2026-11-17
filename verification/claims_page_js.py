"""检查索赔页面脚本的语法：把 page.py 里的脚本替换占位符后交给 node --check。"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.employees.claims import page

SCRIPTS = {
    "read": page.READ.replace("__INPUT__", json.dumps({"origin": "https://example.test",
                                                       "shipmentId": "FBA123456789"})),
    "inquiry": page.INQUIRY.replace("__SHIPMENT__", json.dumps("FBA123456789")),
    "write": page.WRITE.replace("__INPUT__", json.dumps({"shipmentId": "FBA123456789",
                                                         "action": "read"})),
    "preview": page.PREVIEW,
    "click": page.CLICK_SUBMIT,
    "stage": page.STAGE_FILE.replace("__KEY__", json.dumps("k")).replace("__CHUNK__", json.dumps("x")),
}
folder = ROOT / ".tmp-probe" / "claim-js"
folder.mkdir(parents=True, exist_ok=True)
failed = []
for name, script in SCRIPTS.items():
    path = folder / f"{name}.js"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
    if result.returncode:
        failed.append((name, result.stderr.strip()[:500]))
print("页面脚本语法检查：", "全部通过" if not failed else failed)
sys.exit(1 if failed else 0)
