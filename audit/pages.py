#!/usr/bin/env python3
"""拆页做底稿 + 逐页指纹。

把 PDF 拆成 每页 {文本层, 渲染图 PNG, sha256 指纹} 的"底稿"，作为所有主审/复核的唯一事实源。

指纹口径：page_digest = sha256(文本层字节 + 渲染图 PNG 字节) —— 绑定 PDF 真实内容，
    识图描述（vision）是派生数据，不影响指纹；PDF 内容一变，旧结论自动 STALE。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path


for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")


def _parse_pages(spec: str | None, n_pages: int) -> set[int] | None:
    """spec 为空=全部；"1,3,5"=指定页（1-based）；返回 None 表示全部。"""
    if not spec or spec.strip().lower() in ("all", "*"):
        return None
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    out = {p for p in out if 1 <= p <= n_pages}
    return out or None


def build_manifest(pdf: Path, out_dir: Path, dpi: int = 120, pages: set[int] | None = None) -> Path:
    try:
        import pymupdf as fitz
    except ImportError as exc:
        raise RuntimeError("需要 pymupdf：pip install pymupdf") from exc

    doc = fitz.open(str(pdf))
    n = doc.page_count
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"pdf": str(pdf.resolve()), "n_pages": n, "dpi": dpi, "pages": []}
    for i in range(n):
        pageno = i + 1
        if pages is not None and pageno not in pages:
            continue
        page = doc[i]
        text = page.get_text("text")
        png_name = f"page_{pageno:04d}.png"
        png_path = out_dir / png_name
        pix = page.get_pixmap(dpi=dpi)
        pix.save(str(png_path))
        png_bytes = png_path.read_bytes()
        digest = hashlib.sha256(text.encode("utf-8") + b"\0" + png_bytes).hexdigest()
        txt_name = f"page_{pageno:04d}.txt"
        (out_dir / txt_name).write_text(text, encoding="utf-8")
        manifest["pages"].append({
            "page": pageno,
            "digest": digest,
            "text_chars": len(text),
            "vision_chars": 0,
            "png": png_name,
            "txt": txt_name,
        })
    doc.close()

    h = hashlib.sha256()
    for p in manifest["pages"]:
        h.update(p["digest"].encode("utf-8"))
    manifest["digest"] = h.hexdigest()

    mp = out_dir / "manifest.json"
    mp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return mp


def main() -> int:
    ap = argparse.ArgumentParser(description="拆页做底稿 + 逐页指纹")
    ap.add_argument("--pdf", required=True, help="PDF 路径")
    ap.add_argument("--out", default=None, help="底稿输出目录（默认 state/manuscript）")
    ap.add_argument("--pages", default=None, help='页范围，如 "1,3,5" 或 "1-10"，默认全部')
    ap.add_argument("--dpi", type=int, default=120, help="渲染分辨率（默认 120）")
    args = ap.parse_args()

    pdf = Path(args.pdf)
    if not pdf.exists():
        print(f"ERROR pdf not found: {pdf}", file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else (Path(__file__).resolve().parent / "state" / "manuscript")

    # 先取页数用于解析 --pages
    try:
        import pymupdf as fitz
        n = fitz.open(str(pdf)).page_count
    except ImportError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2

    pages = _parse_pages(args.pages, n)
    try:
        mp = build_manifest(pdf, out, args.dpi, pages)
    except RuntimeError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    print(f"MANIFEST {mp} n_pages={manifest['n_pages']} extracted={len(manifest['pages'])} digest={manifest['digest'][:8]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
