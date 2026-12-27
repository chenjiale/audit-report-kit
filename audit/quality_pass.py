#!/usr/bin/env python3
"""质量补审：证据充分性审查 + 风险分级校准 + 反向审计（红队）。

对已有 findings 做第二层审查（不重新跑主审）：

1) evidence pass（每审计视角一次模型调用，模型 ≠ 主审 ≠ 复核）
   - 判断每条 finding 的 anchor 是否"足以支撑"结论：sufficiency=sufficient|partial|insufficient
   - 给出四维字段：impact(高/中/低) / likelihood(高/中/低) / control(缺失/部分/具备)
   - 风险级别由确定性规则 contract.calibrate_severity() 计算，**票数不参与级别判定**
   - 规则：insufficient → 待核；partial 不得单列为 P0；等

2) redteam pass（全局一次模型调用）
   - 专门找事实错误 / 过度推断 / 反例 / 遗漏，输出 objections 指向 finding 编号
   - 有异议的 P0 生效级别降为"待核"（disputed=True），进入人工裁决

用法：
    python audit/quality_pass.py --manuscript audit/state/manuscript/manifest.json \
        --state audit/state --config audit/perspectives.json
    （默认 evidence + redteam 都跑；可加 --evidence / --redteam 只跑其一）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import providers  # noqa: E402
import contract  # noqa: E402
import report as report_mod  # noqa: E402
from contract import (calibrate_severity, clean_page_text, effective_severity,  # noqa: E402
                      locate_anchor, now_iso, sanitize, SUFFICIENCY_LEVELS)

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")


def _load_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return default


def load_pages(manifest_path: Path) -> tuple[dict, dict[int, str]]:
    manifest = _load_json(manifest_path, {}) or {}
    base = manifest_path.parent
    pages: dict[int, str] = {}
    for p in manifest.get("pages", []):
        txt = (base / p["txt"]).read_text(encoding="utf-8")
        vis = base / f"page_{p['page']:04d}.vision.txt"
        if vis.exists():
            txt = txt + "\n" + vis.read_text(encoding="utf-8")
        pages[p["page"]] = clean_page_text(txt)
    return manifest, pages


def _find_json(text: str):
    if not text or not text.strip():
        return None
    body = text.strip()
    if body.startswith("```"):
        body = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", body)
        if body.endswith("```"):
            body = body[:-3].strip()
    s, e = body.find("{"), body.rfind("}")
    if s < 0 or e < s:
        return None
    try:
        return json.loads(body[s:e + 1])
    except (json.JSONDecodeError, RecursionError):
        return None


def _write_artifact(state: Path, stem: str, parsed, raw: str) -> str:
    arts = state / "artifacts"
    arts.mkdir(parents=True, exist_ok=True)
    if parsed is not None:
        p = arts / f"{stem}.json"
        p.write_bytes(json.dumps(parsed, ensure_ascii=False, indent=2).encode("utf-8"))
        (arts / f"{stem}.txt").unlink(missing_ok=True)
    else:
        p = arts / f"{stem}.txt"
        p.write_text(raw or "<empty>", encoding="utf-8")
        (arts / f"{stem}.json").unlink(missing_ok=True)
    return str(p)


def _call_model(model_ref: str, prompt: str, timeout: float,
                base_url: str | None, api_key: str | None) -> str:
    base, key, mid, _ = providers.resolve(model_ref, base_url, api_key)
    last = None
    for attempt in range(2):
        try:
            return providers.call_model(base, key, mid, prompt, timeout=timeout)
        except providers.ProviderError as exc:
            if "network error" not in str(exc) or attempt == 1:
                raise
            last = exc
            time.sleep(2)
    raise last  # pragma: no cover


def _ids(records: list[dict]) -> list[tuple[str, str, dict]]:
    items = []
    for r in records:
        code = (r.get("perspective") or "X").split("_")[0]
        for i, f in enumerate(r.get("findings", [])):
            items.append((f"F{code}-{i + 1:02d}", r.get("name", r.get("perspective", "")), f))
    return items


def build_evidence_prompt(rubric: str, pname: str, findings: list[dict],
                          pages: dict[int, str], decision_stage: str) -> str:
    body = "\n\n".join(f"[第{p}页]\n{t}" for p, t in sorted(pages.items()))
    flines = []
    for i, f in enumerate(findings):
        flines.append(f"[{i}] 页{f.get('page')} | 初判 {f.get('severity')} | 票数 {f.get('votes', 0)} | "
                      f"锚点「{f.get('anchor', '')}」| 结论：{f.get('why', '')}")
    return (
        "你是甲方审计的「证据充分性与风险校准」独立审查员，只输出 JSON。\n\n"
        + rubric.strip()
        + f"\n\n本次决策阶段基准：{decision_stage}\n"
        + "\n\n被审计材料（页码为物理页序）：\n" + body
        + f"\n\n待审查发现清单（视角：{pname}）：\n" + "\n".join(flines)
        + "\n\n请对每条发现返回 checks（idx 对应上面的 [i]），严格按输出契约 JSON。"
    )


def evidence_pass(manifest_path: Path, state: Path, config: dict, args) -> dict:
    manifest, pages = load_pages(manifest_path)
    records = _load_json(state / "findings.json", []) or []
    digest = manifest.get("digest", "")
    sha8 = digest[:8]
    model_ref = config.get("evidence_reviewer")
    stage = config.get("decision_stage", "支撑集团级规模化推广 / 签约验收")
    rubric_path = Path(__file__).resolve().parent / "rubric" / "07_evidence_sufficiency.md"
    rubric = rubric_path.read_text(encoding="utf-8") if rubric_path.exists() else ""

    summary = {"model": model_ref, "ok": True, "ts": now_iso(), "errors": [],
               "perspectives": []}

    def _one(rec: dict) -> dict:
        findings = rec.get("findings", [])
        if not findings:
            return {"perspective": rec.get("name"), "ok": True, "skipped": True}
        # 断点续跑：该视角若全部 finding 已有充分性+校准结果，则跳过（省额度）
        if all(f.get("sufficiency") in SUFFICIENCY_LEVELS and f.get("calibrated_severity")
               for f in findings):
            return {"perspective": rec.get("name"), "ok": True, "skipped": True,
                    "checks": len(findings), "missing": 0}
        prompt = build_evidence_prompt(rubric, rec.get("name", ""), findings, pages, stage)
        try:
            raw = _call_model(model_ref, prompt, args.timeout, args.base_url, args.api_key)
        except Exception as exc:
            return {"perspective": rec.get("name"), "ok": False, "error": f"{type(exc).__name__}: {exc}",
                    "artifact": None}
        parsed = _find_json(raw)
        checks = parsed.get("checks") if isinstance(parsed, dict) and isinstance(parsed.get("checks"), list) else None
        art = _write_artifact(
            state,
            f"quality_evidence.{sha8}.{sanitize(rec.get('perspective', 'p'))}.{sanitize(model_ref or 'model')}",
            {"perspective": rec.get("name"), "model": model_ref, "checks": checks} if checks is not None else None,
            raw,
        )
        by_idx = {}
        if checks:
            for c in checks:
                if isinstance(c, dict) and isinstance(c.get("idx"), int):
                    by_idx[c["idx"]] = c
        missing_n = 0
        for i, f in enumerate(findings):
            ch = by_idx.get(i)
            if ch:
                suff = str(ch.get("sufficiency", "")).strip().lower()
                missing = str(ch.get("missing", "") or "").strip()
                impact = str(ch.get("impact", "") or "").strip()
                lik = str(ch.get("likelihood", "") or "").strip()
                control = str(ch.get("control", "") or "").strip()
                note = str(ch.get("note", "") or "").strip()
            else:
                suff, missing, impact, lik, control, note = "insufficient", "", "", "", "", "证据充分性审查未返回该条"
                missing_n += 1
            if suff not in SUFFICIENCY_LEVELS:
                suff = "insufficient"
            f["severity_model"] = f.get("severity")
            f["sufficiency"] = suff
            f["missing_evidence"] = missing
            f["calibration"] = {"impact": impact, "likelihood": lik, "control": control, "note": note}
            f["calibrated_severity"] = calibrate_severity(suff, impact, control, lik)
        return {"perspective": rec.get("name"), "ok": True, "checks": len(checks or []),
                "missing": missing_n, "artifact": art}

    with ThreadPoolExecutor(max_workers=min(max(1, args.workers), max(1, len(records)))) as ex:
        results = list(ex.map(_one, records))

    for res in results:
        summary["perspectives"].append(res)
        if not res.get("ok"):
            summary["ok"] = False
            summary["errors"].append(f"{res.get('perspective')}: {res.get('error', '')[:180]}")
        elif res.get("skipped"):
            print(f"EVIDENCE {res.get('perspective')} SKIP (already done)")
        else:
            print(f"EVIDENCE {res.get('perspective')} ok checks={res.get('checks', 0)} missing={res.get('missing', 0)}")

    # 写回 findings
    (state / "findings.json").write_bytes(
        (json.dumps(records, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    # 台账记录
    ledger = state / "closeout.jsonl"
    with open(ledger, "a", encoding="utf-8") as fh:
        for res in results:
            fh.write(json.dumps({"by": "runner", "kind": "quality_evidence", "ts": now_iso(),
                                 "model": model_ref, "sha_before": digest, "sha_after": digest,
                                 "result": res}, ensure_ascii=False) + "\n")
    return summary


def build_redteam_prompt(rubric: str, items: list[tuple[str, str, dict]],
                         pages: dict[int, str]) -> str:
    body = "\n\n".join(f"[第{p}页]\n{t}" for p, t in sorted(pages.items()))
    flines = []
    for fid, pname, f in items:
        sev = effective_severity(f)
        flines.append(f"{fid} | {pname} | 页{f.get('page')} | 级别{sev} | 票数{f.get('votes', 0)} | "
                      f"锚点「{f.get('anchor', '')}」| 结论：{f.get('why', '')} | 建议：{f.get('ask', '')}")
    return (
        "你是反向审计（红队）审查员，任务是**对下面的审计结论做对抗性检验**（找事实错误、过度推断、反例），"
        "不是再找新问题，只输出 JSON。\n\n"
        + rubric.strip()
        + "\n\n被审计材料（页码为物理页序）：\n" + body
        + "\n\n待检验的审计发现（编号 | 视角 | 页 | 级别 | 票数 | 锚点 | 结论 | 建议）：\n"
        + "\n".join(flines)
        + "\n\n只输出 JSON：{\"objections\":[...]}，没有异议返回 {\"objections\":[]}。"
    )


def redteam_pass(manifest_path: Path, state: Path, config: dict, args) -> dict:
    manifest, pages = load_pages(manifest_path)
    records = _load_json(state / "findings.json", []) or []
    digest = manifest.get("digest", "")
    sha8 = digest[:8]
    model_ref = config.get("redteam")
    rubric_path = Path(__file__).resolve().parent / "rubric" / "08_redteam.md"
    rubric = rubric_path.read_text(encoding="utf-8") if rubric_path.exists() else ""
    items = _ids(records)
    summary = {"model": model_ref, "ok": True, "ts": now_iso(), "objections": 0, "errors": []}

    if not model_ref:
        summary["ok"] = False
        summary["errors"].append("config missing redteam model")
        return summary

    prompt = build_redteam_prompt(rubric, items, pages)
    try:
        raw = _call_model(model_ref, prompt, args.timeout, args.base_url, args.api_key)
    except Exception as exc:
        summary["ok"] = False
        summary["errors"].append(f"{type(exc).__name__}: {exc}")
        return summary
    parsed = _find_json(raw)
    objs = parsed.get("objections") if isinstance(parsed, dict) and isinstance(parsed.get("objections"), list) else None
    art = _write_artifact(
        state, f"quality_redteam.{sha8}.{sanitize(model_ref)}",
        {"model": model_ref, "objections": objs} if objs is not None else None,
        raw,
    )
    fmap = {fid: f for fid, _, f in items}
    n = 0
    for o in (objs or []):
        if not isinstance(o, dict):
            continue
        target = str(o.get("target", "")).strip()
        f = fmap.get(target)
        if not f:
            continue
        obj = {"type": str(o.get("type", "")).strip(),
               "anchor": str(o.get("anchor", "") or "").strip(),
               "objection": str(o.get("objection", "") or "").strip(),
               "fix": str(o.get("fix", "") or "").strip()}
        if obj["anchor"]:
            pg, ratio = locate_anchor(obj["anchor"], pages)
            obj["anchor_page"] = pg
            obj["anchor_ratio"] = ratio
        f.setdefault("redteam", []).append(obj)
        f["has_objection"] = True
        n += 1

    # 反方异议针对 P0 → 生效级别降为待核（disputed）
    for fid, _, f in items:
        if f.get("has_objection"):
            base_sev = f.get("calibrated_severity") or f.get("severity")
            if base_sev == "P0":
                f["disputed"] = True

    summary["objections"] = n
    summary["artifact"] = art
    if objs is None:
        summary["ok"] = False
        summary["errors"].append("redteam output unparseable")

    (state / "findings.json").write_bytes(
        (json.dumps(records, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    with open(state / "closeout.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"by": "runner", "kind": "quality_redteam", "ts": now_iso(),
                             "model": model_ref, "sha_before": digest, "sha_after": digest,
                             "result": summary}, ensure_ascii=False) + "\n")
    print(f"REDTEAM ok={summary['ok']} objections={n}")
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="质量补审：证据充分性 / 风险校准 / 反向审计")
    ap.add_argument("--manuscript", required=True, help="manifest.json 路径")
    ap.add_argument("--state", required=True, help="state 目录")
    ap.add_argument("--config", required=True, help="perspectives.json")
    ap.add_argument("--evidence", action="store_true", help="运行证据充分性与风险校准")
    ap.add_argument("--redteam", action="store_true", help="运行反向审计（红队）")
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--workers", type=int, default=3, help="证据审查并行数（默认 3，过大易超时）")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--api-key", default=None)
    args = ap.parse_args()

    mp = Path(args.manuscript)
    state = Path(args.state)
    cfg_path = Path(args.config)
    if not mp.exists() or not (state / "findings.json").exists() or not cfg_path.exists():
        print("ERROR manuscript/findings/config not found", file=sys.stderr)
        return 2
    config = _load_json(cfg_path, {}) or {}
    run_evidence = args.evidence or not args.redteam
    run_redteam = args.redteam or not args.evidence

    qpath = state / "quality.json"
    quality = _load_json(qpath, {}) or {}
    if run_evidence:
        quality["evidence"] = evidence_pass(mp, state, config, args)
    if run_redteam:
        quality["redteam"] = redteam_pass(mp, state, config, args)
    qpath.write_bytes((json.dumps(quality, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    # 重新生成报告
    rp = report_mod.write_report(mp, state, cfg_path)
    print(f"REPORT {rp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
