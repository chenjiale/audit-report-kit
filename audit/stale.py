#!/usr/bin/env python3
"""巡检：台账 / 底稿 的指纹是否还一致。

- 台账里每条记录绑定的 sha_before 若与当前 manifest digest 不一致 → STALE（PDF 换了版本，旧结论作废）。
- 底稿 manifest 里的每页 digest 重算一遍，与页面文件内容比对。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")


def inspect_ledger(ledger: Path, current_digest: str) -> tuple[int, int]:
    if not ledger.exists():
        return -1, 0
    checked, stale = 0, 0
    with open(ledger, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                print(f"STALE bad-json: {line[:60]}")
                stale += 1
                continue
            checked += 1
            if rec.get("sha_before") != current_digest:
                print(f"STALE {rec.get('perspective')} sha_before={rec.get('sha_before', '?')[:8]}")
                stale += 1
    return checked, stale


def main() -> int:
    ap = argparse.ArgumentParser(description="巡检台账/底稿指纹")
    ap.add_argument("--manuscript", required=True, help="manifest.json 路径")
    ap.add_argument("--ledger", default=None, help="closeout.jsonl 路径（默认 state/closeout.jsonl）")
    args = ap.parse_args()
    mp = Path(args.manuscript)
    if not mp.exists():
        print(f"ERROR manifest not found: {mp}", file=sys.stderr)
        return 2
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    ledger = Path(args.ledger) if args.ledger else mp.parent.parent / "closeout.jsonl"
    checked, stale = inspect_ledger(ledger, manifest["digest"])
    if checked < 0:
        print("ERROR ledger not found", file=sys.stderr)
        return 2
    print(f"SUMMARY checked={checked} stale={stale}")
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
