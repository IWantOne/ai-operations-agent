"""codex 错误归类：凡 codex 导致的停止，统一显示 codex有问题。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from agent_platform.tools.codex import failure_reason


def main():
    quota = failure_reason(1, "Reading additional input from stdin...\n"
                             "ERROR codex_models_manager: failed to refresh available models", "")
    assert quota == "codex有问题", quota
    limit = failure_reason(1, "You've hit your usage limit. Try again later.", "")
    assert limit == "codex有问题", limit
    other = failure_reason(7, "unexpected crash", "")
    assert other == "codex有问题", other
    print("codex 错误归类校验通过：统一显示 codex有问题")


if __name__ == "__main__":
    main()
