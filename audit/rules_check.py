#!/usr/bin/env python3
"""规则检查（零模型成本）：关键词 0 命中 + 数字/日期/页码抽取。

确定性、可复算。输出带 page + 原文片段，作为 finding 的锚点来源，
也是"结论有对应被审计内容"最硬的一层（0 命中是证据，不是推断）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

# 默认关键词清单（按审计视角分组）。0 命中 = 全篇未见 = 证据。
KEYWORDS = {
    "compliance": ["等保", "密评", "国密", "SM2", "备案", "信创", "国产化", "鸿蒙",
                   "数据出境", "ISO27001", "资质", "密码法"],
    "commercial": ["单价", "报价", "价格", "总价", "License", "SLA", "预算", "合同"],
    "security": ["离职", "两步验证", "2FA", "代码签名", "前向保密", "WORM", "SIEM", "mTLS", "DLP"],
    "data": ["训练", "蒸馏", "出域", "删除", "留存", "对象存储"],
    "delivery": ["验收标准", "里程碑", "驻场", "响应时限", "回滚"],
    "evidence": ["示例", "充分证明", "规模化推广"],
}

NUM_RE = re.compile(r"(?:[0-9][0-9,\.]{0,18}(?:万|亿|千|百)?(?:点|条|人|次|个|元|/月|%)|约[0-9][0-9,\.]*(?:万|亿)?(?:点|条|人|次|个|元|%))")
DATE_RE = re.compile(r"(?:20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}日?|\d{1,2}月\d{1,2}日)")


def load_pages(manifest_path: Path) -> tuple[dict, dict[int, str]]:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    base = Path(manifest_path).parent
    pages: dict[int, str] = {}
    for p in manifest["pages"]:
        txt = (base / p["txt"]).read_text(encoding="utf-8")
        vis = base / f"page_{p['page']:04d}.vision.txt"
        if vis.exists():
            txt = txt + "\n" + vis.read_text(encoding="utf-8")
        pages[p["page"]] = txt
    return manifest, pages


def snippet(text: str, pos: int, width: int = 40) -> str:
    return text[max(0, pos - width // 2):pos + width].replace("\n", " ").strip()


def check(manifest_path: Path, keywords: dict[str, list[str]] | None = None) -> dict:
    manifest, pages = load_pages(manifest_path)
    kw = keywords or KEYWORDS
    all_text = {p: pages[p] for p in pages}

    keyword_report: dict[str, dict] = {}
    for group, words in kw.items():
        for w in words:
            hits = []
            for page, text in all_text.items():
                start = 0
                while True:
                    i = text.find(w, start)
                    if i < 0:
                        break
                    hits.append({"page": page, "snippet": snippet(text, i)})
                    start = i + len(w)
            keyword_report.setdefault(group, {})[w] = {"count": len(hits), "hits": hits[:5]}

    numbers = []
    for page, text in all_text.items():
        for m in NUM_RE.finditer(text):
            numbers.append({"page": page, "value": m.group(0), "snippet": snippet(text, m.start())})

    dates = []
    for page, text in all_text.items():
        for m in DATE_RE.finditer(text):
            dates.append({"page": page, "value": m.group(0), "snippet": snippet(text, m.start())})

    return {
        "manifest": str(manifest_path),
        "digest": manifest["digest"],
        "keywords": keyword_report,
        "numbers": numbers,
        "dates": dates,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="规则检查（零模型）")
    ap.add_argument("--manuscript", required=True, help="manifest.json 路径")
    ap.add_argument("--out", default=None, help="结果 JSON 输出路径")
    args = ap.parse_args()
    if not Path(args.manuscript).exists():
        print(f"ERROR manifest not found: {args.manuscript}", file=sys.stderr)
        return 2
    result = check(Path(args.manuscript))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"RULES out={args.out}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
