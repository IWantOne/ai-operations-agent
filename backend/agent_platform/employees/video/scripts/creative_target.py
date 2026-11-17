"""Resolve the store's live page target for the Creative Studio adapters.

The target is read from the browser debugging port; no external page command and no
CLI process. The probe runs against the active page and reports its target id.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from page_bridge import resolve as resolve_page


def resolve(debug_port, timeout=45):
    return resolve_page(int(debug_port), timeout=timeout)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--debug-port", required=True, type=int)
    parser.add_argument("--output")
    args = parser.parse_args()
    binding = resolve(args.debug_port)
    text = json.dumps(binding, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
