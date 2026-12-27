#!/usr/bin/env python3
"""审计报告生成器 —— 把 findings / 规则检查 / 底稿 / 台账 / 质量补审 组织成专业审计报告 + 领导一页纸。

要素：
  封面元信息 → 决策者摘要（一页纸）→ 0 结论摘要 → 1 对象与范围 → 2 依据与标准
  → 3 审计方法论与证据链 → 4 执行情况 → 5 分维度评价与风险评级 → 6 问题清单（P0/P1/P2）
  → 7 证据充分性与风险分级校准 → 8 反向审计意见 → 9 待核项（人工复核）
  → 10 整改要求与建议 → 11 审计局限与声明 → 12 附录 → 签发与复核

用法（从已有 state 重生成，不调模型）：
    python audit/report.py --manuscript audit/state/manuscript/manifest.json \
        --state audit/state --config audit/perspectives.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import now_iso, effective_severity  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

PERSPECTIVE_BASIS = {
    "商务/采购": "采购与商务审查要点：报价完整性与单价、SLA/违约责任、License/TCO、采购标的与立项边界、RACI",
    "合规/信创": "合规硬门槛：等保、密评、国密(SM2/3/4)、生成式AI备案、ISO27001、信创/国产化/鸿蒙、数据出境",
    "安全/隐私": "IAM 4A（Account/AuthN/AuthZ/Audit）+ 密码治理 + 供应链安全 + DLP/防泄漏",
    "数据与AI治理": "数据权属/分级/出域、训练与蒸馏、删除与留存、模型边界、知识库与 Agent 治理",
    "架构/技术": "企业架构 4A（BA/DA/AA/TA）：业务/数据/应用/技术架构就绪度、HA/DR、容量与网络边界",
    "实施交付/运维验收": "实施里程碑、量化验收标准、运维 SLA、应急回滚、与存量系统分工",
}

TERMS = [
    ("P0", "阻断级问题：不补齐则不能通过审批 / 不能签约"),
    ("P1", "推广前必须补齐"),
    ("P2", "材料质量 / 表述类问题"),
    ("待核", "证据不足 / 锚点未核 / 有反方异议 → 不得当作已确认事实，需人工复核"),
    ("票数", "命中该问题的不同主审模型数（上限 = 主审模型数）；≥2 为强共识，1 为单模型独有"),
    ("锚点", "逐字引自被审计材料的原文摘句，绑定物理页号，用于核验结论有据可查"),
    ("锚点核验", "确定性定位（在底稿中逐字定位到该页）+ 独立复核模型复核（是否断章取义）"),
    ("独立复审", "复核模型 ≠ 任一主审模型，逐条核对锚点/上下文/结论，五道反刷绿门全过记为通过"),
    ("证据充分性", "独立证据审查模型判断 anchor 原文是否足以支撑结论：sufficient / partial / insufficient"),
    ("风险分级校准", "按 业务影响 × 发生可能性 × 现有控制 由确定性规则算级别；票数只作共识度，不参与定级"),
    ("反向审计（红队）", "独立角色专门找结论中的事实错误、过度推断、反例；有异议的 P0 降为待核交人工裁决"),
    ("底稿指纹", "逐页 sha256(文本层 + 渲染图字节)，绑定 PDF 真实内容；PDF 一变旧结论自动失效"),
    ("STALE", "底稿指纹与台账记录不一致 → 旧结论作废"),
]


def _load_json(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return default


def _cell(s) -> str:
    return str(s or "").replace("|", "\\|").replace("\n", " ").strip()


def _anchor_cell(s) -> str:
    return "`" + _cell(s).replace("`", "'") + "`"


def _vote_label(f) -> str:
    v = f.get("votes", 0)
    return f"{v}票·{'强共识' if f.get('consensus') else '单模型独有'}"


def _anchor_state(f) -> str:
    return "✓" if f.get("anchor_ok") else "⚠未核"


def _suff_label(f) -> str:
    s = f.get("sufficiency")
    if s == "sufficient":
        return "充分"
    if s == "partial":
        return "部分"
    if s == "insufficient":
        return "不足"
    return "未审"


def _sev_label(f) -> str:
    eff = effective_severity(f)
    if f.get("calibrated_severity") or f.get("severity_model"):
        init = f.get("severity_model") or f.get("severity") or "—"
        if f.get("disputed"):
            return f"{init}→待核(异议)"
        if eff != init:
            return f"{init}→{eff}"
        return eff
    if f.get("disputed"):
        return "待核(异议)"
    return eff


def _rating(p0_cons: int, p0: int, p1_cons: int, p1: int) -> str:
    if p0_cons >= 1:
        return "高"
    if p0 >= 1 or p1_cons >= 1:
        return "中"
    if p1 >= 1:
        return "关注"
    return "低"


_RATING_ORDER = {"高": 3, "中": 2, "关注": 1, "低": 0}


def _detect_footer_offset(manifest: dict, mdir: Path):
    pairs = []
    for p in manifest.get("pages", []):
        tp = mdir / p.get("txt", "")
        if not tp.exists():
            continue
        first = ""
        for ln in tp.read_text(encoding="utf-8", errors="replace").splitlines():
            if ln.strip():
                first = ln.strip()
                break
        if re.fullmatch(r"\d{1,3}", first):
            pairs.append((p["page"], int(first)))
    return [(pg, ft) for pg, ft in pairs if ft != pg]


def _stats(records: list[dict]) -> dict:
    rows = []
    total = {"n": 0, "P0": 0, "P1": 0, "P2": 0, "pending": 0,
             "c3": 0, "c2": 0, "c1": 0, "p0_cons": 0, "p1_cons": 0,
             "af": 0, "ind_ok": 0, "disputed": 0, "objections": 0,
             "suff": {"sufficient": 0, "partial": 0, "insufficient": 0, "none": 0},
             "model_P0": 0, "model_P1": 0, "model_P2": 0}
    for r in records:
        fs = r.get("findings", [])
        p = {"P0": 0, "P1": 0, "P2": 0}
        pending = 0
        mp = {"P0": 0, "P1": 0, "P2": 0}
        v = {3: 0, 2: 0, 1: 0}
        suff = {"sufficient": 0, "partial": 0, "insufficient": 0, "none": 0}
        af = disputed = objections = 0
        p0c = p1c = 0
        for f in fs:
            sev = effective_severity(f)
            if sev in p:
                p[sev] += 1
            else:
                pending += 1
            init = f.get("severity_model") or f.get("severity") or "P2"
            if init in mp:
                mp[init] += 1
            sv = f.get("sufficiency")
            suff[sv if sv in ("sufficient", "partial", "insufficient") else "none"] += 1
            if f.get("disputed"):
                disputed += 1
            if f.get("has_objection"):
                objections += 1
            vv = f.get("votes", 0)
            v[3 if vv >= 3 else (2 if vv == 2 else 1)] += 1
            if not f.get("anchor_ok"):
                af += 1
            if f.get("consensus"):
                if sev == "P0":
                    p0c += 1
                elif sev == "P1":
                    p1c += 1
        rows.append({"r": r, "n": len(fs), "p": p, "pending": pending, "mp": mp,
                     "v": v, "suff": suff, "af": af, "disputed": disputed,
                     "objections": objections, "p0c": p0c, "p1c": p1c})
        total["n"] += len(fs)
        for k in p:
            total[k] += p[k]
        total["pending"] += pending
        for k in mp:
            total["model_" + k] += mp[k]
        for k in suff:
            total["suff"][k] += suff[k]
        total["c3"] += v[3]
        total["c2"] += v[2]
        total["c1"] += v[1]
        total["p0_cons"] += p0c
        total["p1_cons"] += p1c
        total["af"] += af
        total["disputed"] += disputed
        total["objections"] += objections
        if r.get("independent"):
            total["ind_ok"] += 1
    return {"rows": rows, "total": total}


def _prepare(manifest_path, state_dir, config_path, records):
    manifest_path = Path(manifest_path)
    state_dir = Path(state_dir)
    config_path = Path(config_path)
    manifest = _load_json(manifest_path, {}) or {}
    if records is None:
        records = _load_json(state_dir / "findings.json", []) or []
    rules = _load_json(state_dir / "rules.json", {}) or {}
    config = _load_json(config_path, {}) or {}
    quality = _load_json(state_dir / "quality.json", {}) or {}

    mdir = manifest_path.parent
    vision_pages = sorted(
        int(m.group(1)) for p in mdir.glob("page_*.vision.txt")
        if (m := re.match(r"page_(\d+)\.vision\.txt$", p.name))
    )
    digest = manifest.get("digest", "")
    n_pages = manifest.get("n_pages", len(manifest.get("pages", [])))
    pdf_name = Path(manifest.get("pdf", "（未知）")).name
    today = now_iso()[:10]
    report_id = f"AR-{today.replace('-', '')}-{digest[:8] or 'unknown'}"
    stats = _stats(records)
    tot = stats["total"]
    kw = rules.get("keywords", {}) if isinstance(rules, dict) else {}
    kw_zero = [(g, w) for g, words in kw.items() for w, d in words.items() if d.get("count", 0) == 0]
    kw_hit = [(g, w, d.get("count", 0)) for g, words in kw.items() for w, d in words.items()
              if d.get("count", 0) > 0]
    art_dir = state_dir / "artifacts"
    art_n = len(list(art_dir.glob("*"))) if art_dir.exists() else 0

    if tot["p0_cons"] >= 1:
        conclusion = (f"不通过 —— 不建议按现方案批准。存在 {tot['p0_cons']} 项阻断级(P0)强共识问题、"
                      f"P0 共 {tot['P0']} 项；须逐项整改并复审通过后再议。")
    elif tot["P0"] >= 1:
        conclusion = f"附条件不通过 —— 存在 {tot['P0']} 项 P0（未达强共识），需逐项确认。"
    elif tot["pending"] >= 1 and tot["p1_cons"] >= 1:
        conclusion = (f"附条件通过（有待核项）—— 存在 {tot['pending']} 项待人工复核，"
                      f"推广前须补齐 {tot['p1_cons']} 项 P1 强共识问题。")
    elif tot["pending"] >= 1:
        conclusion = f"待定 —— 存在 {tot['pending']} 项待人工复核（证据不足/反方异议/锚点未核），复核后再定论。"
    elif tot["p1_cons"] >= 1:
        conclusion = f"附条件通过 —— 推广前须补齐 {tot['p1_cons']} 项 P1 强共识问题。"
    else:
        conclusion = "通过 / 低风险。"

    overall_rating = "低"
    for row in stats["rows"]:
        rt = _rating(row["p0c"], row["p"]["P0"], row["p1c"], row["p"]["P1"])
        if _RATING_ORDER[rt] > _RATING_ORDER[overall_rating]:
            overall_rating = rt

    items: list[tuple[str, str, dict]] = []
    for r in records:
        code = (r.get("perspective") or "X").split("_")[0]
        for i, f in enumerate(r.get("findings", [])):
            items.append((f"F{code}-{i + 1:02d}", r.get("name", r.get("perspective", "")), f))

    return {
        "manifest_path": manifest_path, "state_dir": state_dir, "config_path": config_path,
        "manifest": manifest, "records": records, "rules": rules, "config": config,
        "quality": quality, "mdir": mdir, "vision_pages": vision_pages, "digest": digest,
        "n_pages": n_pages, "pdf_name": pdf_name, "today": today, "report_id": report_id,
        "stats": stats, "tot": tot, "kw_zero": kw_zero, "kw_hit": kw_hit, "art_n": art_n,
        "conclusion": conclusion, "overall_rating": overall_rating, "items": items,
    }


def _leader_lines(p: dict) -> list[str]:
    """决策者一页纸（领导版，尽量少术语）。"""
    tot = p["tot"]
    items = p["items"]
    L: list[str] = []
    A = L.append
    A("## 决策者摘要（一页纸）\n")
    A("> 给决策者：先看这一页，3 分钟能看完；依据与细节在后文。\n")

    # 一句话结论（通俗版）
    if "附条件不通过" in p["conclusion"]:
        plain = (f"本方案目前**暂不建议批准**（风险评级：{p['overall_rating']}）。"
                 f"有 {tot['P0']} 项阻断级问题需要先确认。")
    elif p["conclusion"].startswith("不通过"):
        plain = (f"本方案目前**不建议批准**（风险评级：{p['overall_rating']}）。"
                 f"有 {tot['P0']} 项“不解决就不能推进”的问题，"
                 f"其中 {tot['p0_cons']} 项由多家模型一致确认；补齐并复审前，不宜规模化推广或签约。")
    elif "附条件通过" in p["conclusion"]:
        plain = (f"本方案**原则上可推进，但要先补齐条件**（风险评级：{p['overall_rating']}）。"
                 f"推广前必须解决 {tot['P1']} 项问题，其中 {tot['p1_cons']} 项多家模型一致确认。")
    elif p["conclusion"].startswith("待定"):
        plain = (f"本方案**暂不能下结论**（风险评级：{p['overall_rating']}）。"
                 f"有 {tot['pending']} 项需要人工复核后再决定。")
    else:
        plain = f"本方案**通过 / 低风险**（风险评级：{p['overall_rating']}）。"
    A(f"**一句话结论**：{plain}\n")
    A(f"**总体风险评级**：{p['overall_rating']}\n")

    # 为什么要谨慎（通俗要点）
    strong_p0 = sorted(
        [it for it in items if effective_severity(it[2]) == "P0"],
        key=lambda it: (-it[2].get("votes", 0), it[2].get("page", 0)),
    )
    strong_p1 = sorted(
        [it for it in items if effective_severity(it[2]) == "P1" and it[2].get("consensus")],
        key=lambda it: (-it[2].get("votes", 0), it[2].get("page", 0)),
    )
    top = strong_p0[:6]
    if len(top) < 3:
        top += strong_p1[:3 - len(top)]
    if top:
        A("**为什么（最需要关注的几个问题）**：\n")
        for i, (fid, pname, f) in enumerate(top, 1):
            why = _cell(f.get("why") or "")
            if len(why) > 70:
                why = why[:70] + "…"
            tag = "（多家模型一致确认）" if f.get("votes", 0) >= 2 else ""
            A(f"{i}. 【{_cell(pname)}】第{f['page']}页：{why} {tag}".rstrip())
        A("")

    # 关键数字
    A("**关键数字**：\n")
    A(f"- 共 {tot['n']} 条发现：**阻断级 P0 {tot['P0']} 条**"
      f"（多家模型一致确认 {tot['p0_cons']} 条）、推广前需补齐 P1 {tot['P1']} 条、材料质量 P2 {tot['P2']} 条。")
    A(f"- 待人工复核 **{tot['pending']} 条**（证据不足 / 锚点未核 / 有反方异议）；"
      f"独立复审 {tot['ind_ok']}/{len(p['records'])} 个视角通过。")
    A(f"- 全文 0 提及的合规硬项：{len(p['kw_zero'])} 项"
      f"（如等保、密评、国密、备案等，见附录 B）。\n")

    # 建议决策
    A("**建议领导拍板的三件事**：\n")
    if p["conclusion"].startswith("不通过") or "附条件不通过" in p["conclusion"]:
        asks = [
            f"是否同意**暂不批准**按现方案推进（尤其集团规模化推广 / 签约），要求乙方先逐项闭环 {tot['P0']} 项阻断级问题（见 §6.1）后再复审？",
            f"是否要求乙方就 {tot['p0_cons']} 项“多家模型一致确认”的阻断级问题逐项书面回应，"
            f"并把数据/安全/合规承诺写入合同与数据处理协议（DPA）？",
            f"是否安排对 {tot['pending']} 项待人工复核项（见 §9）先做线下核验，再进入下一次决策？",
        ]
    elif "附条件通过" in p["conclusion"]:
        asks = [
            "是否同意“原则同意、附条件推进”：推广前必须补齐 P1 项并复审？",
            f"是否把 {tot['p1_cons']} 项强共识 P1 问题列为推广前置条件并写入合同？",
            f"是否安排对 {tot['pending']} 项待人工复核项先核验？",
        ]
    else:
        asks = ["是否同意按本报告结论进入下一流程？",
                f"是否对 {tot['pending']} 项待人工复核项安排核验？",
                "是否将本报告归档为本次决策依据？"]
    for i, a in enumerate(asks, 1):
        A(f"{i}. {a}")
    A("")

    A("**接下来建议怎么读**：\n")
    A("- 只看结论：本页 → §0 摘要")
    A("- 看问题依据：§6 问题清单（先看 §6.1 阻断项）")
    A("- 看方法/证据链/自审：§3 方法论 → §12 附录")
    A("")
    return L


def build_executive(manifest_path, state_dir, config_path, records=None) -> str:
    p = _prepare(manifest_path, state_dir, config_path, records)
    lines = [f"# 决策者一页纸 · 方案审计\n",
             f"> 报告编号 {p['report_id']}｜被审计对象《{p['pdf_name']}》｜审计日期 {p['today']}\n"]
    lines += _leader_lines(p)
    return "\n".join(lines)


def build_report(manifest_path, state_dir, config_path, records=None) -> str:
    p = _prepare(manifest_path, state_dir, config_path, records)
    manifest_path, state_dir, config_path = p["manifest_path"], p["state_dir"], p["config_path"]
    manifest, records, rules, config, quality = p["manifest"], p["records"], p["rules"], p["config"], p["quality"]
    mdir, vision_pages, digest = p["mdir"], p["vision_pages"], p["digest"]
    n_pages, pdf_name, today, report_id = p["n_pages"], p["pdf_name"], p["today"], p["report_id"]
    stats, tot = p["stats"], p["tot"]
    kw_zero, kw_hit, art_n = p["kw_zero"], p["kw_hit"], p["art_n"]
    conclusion, overall_rating, items = p["conclusion"], p["overall_rating"], p["items"]

    L: list[str] = []
    A = L.append

    # ===== 封面元信息 =====
    A("# 方案审计报告\n")
    A("| 项 | 内容 |")
    A("|---|---|")
    A(f"| 报告编号 | {report_id} |")
    A(f"| 被审计对象 | 《{pdf_name}》 |")
    A(f"| 页数 | {n_pages} 页（PDF 物理页序 1–{n_pages}） |")
    A(f"| 被审计对象指纹 | `sha256:{digest}` |")
    A(f"| 审计日期 | {today} |")
    A(f"| 报告版本 | v1.1（自动生成，{now_iso()}） |")
    A(f"| 密级 / 分发 | 内部评审用（含材料原文摘句，可整份） |")
    A(f"| 审计方式 | 规则检查 + 多视角×多模型交叉验证 + 锚点核验 + 独立复核 + 证据充分性审查 + 风险校准 + 反向审计（详见 §3） |")
    A(f"| 审计结论 | **{conclusion}** |")
    A(f"| 总体风险评级 | **{overall_rating}** |")
    A("")

    # ===== 决策者摘要（一页纸） =====
    L.extend(_leader_lines(p))

    # ===== 0. 结论摘要 =====
    A("## 0. 审计结论摘要\n")
    A(f"- **总体结论**：{conclusion}")
    A(f"- **总体风险评级**：{overall_rating}")
    A(f"- **问题统计（按校准后生效级别）**：共 {tot['n']} 条发现 —— P0 {tot['P0']} / P1 {tot['P1']} / P2 {tot['P2']}"
      f"（待核 {tot['pending']}）；强共识(≥2票) {tot['c3'] + tot['c2']} 条（3票 {tot['c3']} + 2票 {tot['c2']}），"
      f"单模型独有 {tot['c1']} 条；锚点未核 {tot['af']} 条。")
    A(f"- **证据与校准**：证据充分 {tot['suff']['sufficient']} / 部分 {tot['suff']['partial']} / "
      f"不足 {tot['suff']['insufficient']}；模型初判 P0 {tot['model_P0']} → 校准后 P0 {tot['P0']}；"
      f"反向异议涉及 {tot['objections']} 条（其中 P0 降待核 {tot['disputed']} 条）。")
    A(f"- **独立复审**：{tot['ind_ok']}/{len(records)} 个审计视角独立复审通过。\n")

    strong = sorted(
        [it for it in items if it[2].get("votes", 0) >= 3 and effective_severity(it[2]) in ("P0", "P1")],
        key=lambda it: (effective_severity(it[2]) != "P0", it[2].get("page", 0)),
    )
    if strong:
        A("**3 票强共识核心发现（最需甲方关注，校准后级别）**：\n")
        for fid, pname, f in strong[:20]:
            A(f"- [{fid}][{pname}] 第{f['page']}页（{effective_severity(f)}）："
              f"「{_cell(f['anchor'])[:56]}」 —— {_cell(f['why'])[:60]}")
        A("")
    A("**建议动作（摘要）**：阻断项见 §6.1，须逐项整改并复审；待人工复核项见 §9。\n")

    # ===== 1. 被审计对象与范围 =====
    A("## 1. 被审计对象与审计范围\n")
    A(f"- 被审计对象：`{pdf_name}`，{n_pages} 页；对象指纹 `sha256:{digest}`；逐页指纹见清单 `{manifest_path.name}`。")
    A("- 审计范围：全篇文本层（51/51 页覆盖）+ 架构/安全图面识图（覆盖物理页 "
      + (", ".join(map(str, vision_pages)) if vision_pages else "无") + "）。")
    mism = _detect_footer_offset(manifest, mdir)
    if mism:
        pgs = [pg for pg, _ in mism]
        fts = [ft for _, ft in mism]
        A(f"- 材料形式缺陷（审计中发现）：物理第 {min(pgs)}–{max(pgs)} 页的页脚页码与物理页序不一致"
          f"（页脚 {min(fts)}–{max(fts)}，相对物理页序偏移）；本报告页号统一采用 PDF 物理页序。")
    A("- 不采信来源：乙方口头说明、邮件补充、会外沟通，一律不作为审计依据。")
    A(f"- 页号口径：均指 PDF 物理页序（1–{n_pages}）。\n")

    # ===== 2. 审计依据与审查标准 =====
    A("## 2. 审计依据与审查标准\n")
    A("| 审计视角 | 审查依据 / 标准 | rubric 文件 |")
    A("|---|---|---|")
    for pp in config.get("perspectives", []):
        nm = pp.get("name", pp.get("id", ""))
        basis = PERSPECTIVE_BASIS.get(nm, "按本视角审查要点")
        A(f"| {_cell(nm)} | {_cell(basis)} | `{_cell(pp.get('rubric', ''))}` |")
    A("")
    A("**输出契约（所有发现必须满足）**：")
    A("- 每条发现必须带 `page`（PDF 物理页号）与 `anchor`（逐字引自底稿的原文摘句）；缺任一 → 丢弃（no_anchor）。")
    A("- `severity`：P0=不补齐不能批 / P1=推广前补齐 / P2=材料质量 / suggestion=建议。")
    A("- 去重后每视角最多 8 条；存在 P0/P1 → `passed=false`。")
    A("- 质量补审契约：证据充分性三档（sufficient/partial/insufficient）；风险校准四维（影响/可能性/控制）；"
      "反向审计异议须指向 finding 编号。\n")

    # ===== 3. 审计方法论与证据链 =====
    A("## 3. 审计方法论与证据链\n")
    A("### 3.1 方法论定位与原则\n")
    A("本报告为**甲方视角的文档符合性审计（desk review）**，不是等保测评、渗透测试、代码审计或法律意见；"
      "方法论内核是「**证据可追溯 + 多模型交叉验证 + 独立复核 + 失败可见**」。\n")
    A("| 原则 | 含义与落地 |")
    A("|---|---|")
    A("| 证据可追溯 | 结论只以被审计材料原文为唯一事实源：每条发现必须绑定 页号 + 逐字锚点，无锚点即丢弃，不写空话 |")
    A("| 多视角覆盖 | 按甲方决策维度拆 6 个相互独立的审计视角，各视角有独立审查清单（rubric） |")
    A("| 多模型交叉验证 | 同视角 3 个不同模型审同一份材料、同一份 rubric 独立出稿；按「页 + 锚点相似」聚类计票，≥2 票=强共识，1 票降级为单模型独有 |")
    A("| 独立复核 | 复核模型 ≠ 任一主审模型，逐条核对：锚点是否逐字存在 / 是否断章取义 / 结论是否过界 |")
    A("| 证据充分性审查 | 独立证据审查模型（≠ 主审 ≠ 复核）判断引文是否足以支撑结论；insufficient → 待核，partial 不得单列 P0 |")
    A("| 风险分级校准 | 级别由 证据充分性 + 业务影响 + 现有控制 + 发生可能性 确定性规则算出；**票数只作共识度、不参与定级** |")
    A("| 反向审计（红队） | 独立红队模型专门找事实错误 / 过度推断 / 反例；有异议的 P0 生效级别降为待核，交人工裁决 |")
    A("| 确定性优先 | 能确定性验算的（关键词 0 命中、数字/日期、锚点定位）不让模型自由发挥；模型只做语义判断 |")
    A("| 失败可见（fail-closed） | 模型调用失败 / 空返回 / 解析失败一律显式记 `no_artifacts` / `child_failed`，绝不静默当作通过 |")
    A("| 可作废 | 底稿逐页指纹绑定 PDF 真实内容；材料一变旧结论自动 STALE |")
    A("")
    A("### 3.2 审计流水线（9 步）\n")
    A("1. **拆页做底稿**：PDF 逐页提取文本层 + 渲染图，逐页 `sha256(文本层+渲染图)` 指纹，绑定 PDF 真实内容。")
    A("2. **识图（可选前置）**：多模态模型把图页转成描述稿文本，补文本层读不到的图面细节（箭头方向、控制点、声明）。")
    A("3. **规则检查（零模型）**：确定性扫描关键词 0 命中、数字/日期抽取；**0 命中是证据不是推断**。")
    A("4. **多视角 × 多模型交叉验证**：每个审计视角由 3 个不同模型对同一份材料、同一份 rubric 独立出稿；"
      "按「页 + 锚点相似」聚类计票：票数 = 命中该问题的不同模型数。")
    A("5. **锚点确定性定位**：把每条发现的 anchor 在底稿中逐字定位到真实页；编页码 / 编原文 / 页号偏移会被拦下。")
    A("6. **独立复核**：复核模型 ≠ 任一主审模型，逐条核对 锚点 / 上下文 / 结论。")
    A("7. **收口台账 + 反刷绿门**：原始产物按模型/角色分文件存储；台账 JSONL 绑指纹；"
      "五道门序 `closeout_self_mark → same_model → no_artifacts → child_failed → sha_mismatch`。")
    A("8. **证据充分性审查 + 风险分级校准**：独立证据审查模型逐条判 `sufficient/partial/insufficient`，"
      "并给出 `影响 / 可能性 / 现有控制` 三字段；级别由确定性规则计算（票数不参与）。")
    A("9. **反向审计（红队）**：独立红队模型对全部结论做对抗性检验（事实错误 / 过度推断 / 反例）；"
      "有异议的 P0 降为待核，进入人工裁决。\n")
    A("### 3.3 判定规则（可复算）\n")
    A("- **锚点核验规则**：归一化后在对应页底稿中逐字命中（或最长公共子串 / 锚点长度 ≥ 0.8）且定位页 = 声明页 → `anchor_ok=true`；"
      "否则标 **⚠未核**（不得当作已确认事实）；复核模型可再降级（断章取义 / 过界）。")
    A("- **交叉验证聚类规则**：同页且两条 `anchor` 的对称相似度 ≥ 0.5 归为一簇；簇内取最高严重度为代表；"
      "票数 = 簇内出现过的不同模型数；≥2 票 → 强共识，1 票 → 单模型独有。")
    A("- **证据充分性规则**：`sufficient`=原文足以直接支撑结论；`partial`=只能部分支撑/需补充；"
      "`insufficient`=原文不足以支撑（仅为声明、无关、或结论超出原文）；`insufficient` → 待核，"
      "`partial` 且初判 P0 → 降为 P1。")
    A("- **风险分级校准规则（确定性，票数不参与）**：影响高 + 控制缺失 → P0；影响高 + 控制部分 + 可能性高 → P0；"
      "影响高（其余）→ P1；影响中 + 控制缺失/部分 → P1；影响中（其余）→ P2；影响低 → P2。")
    A("- **反向审计规则**：任一 finding 若被红队提出异议（`type=fact_error|overreach|counterexample|omission`），"
      "标记“有反方异议”；其中生效级别为 P0 的，降为“待核”，进入人工裁决（`disputed=true`）。")
    A("- **总体结论推导**（自动）：P0 强共识 ≥1 → 不通过；P0 ≥1 → 附条件不通过；"
      "仅有待核项 → 待定；P1 强共识 ≥1 → 附条件通过；否则 通过 / 低风险；总体评级取各视角最高。")
    A("- **页号归因**：统一采用 PDF 物理页序；喂给模型前剥离材料页脚/页眉页码行（材料页脚跳号属材料硬伤，不作定位依据）。\n")
    A("### 3.4 证据学依据（证据三性）\n")
    A("| 证据属性 | 本方法对应机制 |")
    A("|---|---|")
    A("| 真实性 | 逐字锚点 + 底稿逐页指纹 + 模型原始产物留痕（`artifacts/`）+ 报告内容指纹（`report.sha256`） |")
    A("| 相关性 | 视角 rubric 约束 + 页号绑定（物理页序）+ 锚点原文定位 |")
    A("| 充分性 | 3 模型交叉验证票数 + 独立复核 + 规则检查（0 命中=证据）+ **证据充分性审查** + **风险校准** + **反向审计** |")
    A("")
    A("### 3.5 质量控制指标（本次自动计算）\n")
    anchor_ok_n = tot["n"] - tot["af"]
    denom = tot["n"] or 1
    suff_ok = tot["suff"]["sufficient"] + tot["suff"]["partial"]
    A("| 指标 | 数值 |")
    A("|---|---|")
    A(f"| 审计视角有效产出 | {len(records)} 个视角 |")
    A(f"| 独立复审通过 | {tot['ind_ok']}/{len(records)} |")
    A(f"| 锚点核验通过率 | {anchor_ok_n}/{tot['n']}（{anchor_ok_n / denom * 100:.1f}%） |")
    A(f"| 证据充分性（sufficient+partial） | {suff_ok}/{tot['n']}（{suff_ok / denom * 100:.1f}%） |")
    A(f"| 强共识率（≥2 票） | {tot['c3'] + tot['c2']}/{tot['n']}（{(tot['c3'] + tot['c2']) / denom * 100:.1f}%） |")
    A(f"| 风险校准：模型初判 P0 → 校准后 P0 | {tot['model_P0']} → {tot['P0']} |")
    A(f"| 反向审计异议 / P0 降待核 | {tot['objections']} 条 / {tot['disputed']} 条 |")
    A(f"| 规则检查 0 命中项（未见=证据） | {len(kw_zero)} 项 |")
    A(f"| 识图覆盖 | {len(vision_pages)}/{n_pages} 页 |")
    A(f"| 模型原始产物留痕 | {art_n} 个文件 |")
    A("")
    A("### 3.6 方法论局限与偏倚控制\n")
    A("- **材料边界**：仅基于被审计材料纸面内容，不采信口头/邮件补充。")
    A("- **共同盲区**：多模型共享同一底稿，材料完全未提及的风险可能均漏判（因此以规则检查 0 命中作为补充证据）；"
      "**多模型一致 ≠ 审计正确**，模型间相似训练知识与同一 rubric 也可能共同漏判。")
    A("- **票数≠真值 / 票数≠级别**：票数只表示模型间一致性与共识度，不决定风险级别；级别由确定性校准规则计算。")
    A("- **反向审计也是模型**：红队可发现过度推断与反例，但同样受训练与材料边界约束，不能替代人工终审。")
    A("- **校准主观性**：“影响 / 可能性 / 控制”由模型结合材料判断，存在主观性；规则透明可复算但不等于客观真值。")
    A("- **识图覆盖有限**：仅对图面密集页做识图，其余页面仅文本层。")
    A("- **待核项**：锚点未核 / 证据不足 / 反方异议已显式降级并列入 §9，不作为事实依据。\n")
    A("**证据链**：`底稿指纹 → 台账(closeout.jsonl) → 产物(artifacts/) → findings.json → 本报告`，"
      "任一输入变化旧结论自动 STALE。\n")

    # ===== 4. 审计执行情况 =====
    A("## 4. 审计执行情况\n")
    A("| 审计视角 | 主审模型数 | 发现数 | P0 / P1 / P2 / 待核 | 3票 / 2票 / 1票 | 锚点未核 | 独立复审 |")
    A("|---|---|---|---|---|---|---|")
    for row in stats["rows"]:
        r = row["r"]
        ind = "✓ 通过" if r.get("independent") else f"✗ {r.get('independent_reason')}"
        A(f"| {_cell(r.get('name'))} | {len(r.get('author_models', []))} | {row['n']} | "
          f"{row['p']['P0']} / {row['p']['P1']} / {row['p']['P2']} / {row['pending']} | "
          f"{row['v'][3]} / {row['v'][2]} / {row['v'][1]} | {row['af']} | {ind} |")
    A("")
    A(f"- 主审模型（每视角）：{', '.join(config.get('authors', [])) or '（见配置）'}")
    A(f"- 独立复核模型：`{config.get('reviewer', '')}`（∉ 主审模型）")
    A(f"- 证据审查 / 风险校准模型：`{config.get('evidence_reviewer', '')}`（∉ 主审、∉ 复核）")
    A(f"- 反向审计（红队）模型：`{config.get('redteam', '')}`")
    A(f"- 风险校准的决策阶段基准：{config.get('decision_stage', '未配置')}")
    A(f"- 识图模型：`{config.get('vision', '')}`；识图覆盖页：{vision_pages or '无'}")
    ev = quality.get("evidence") if isinstance(quality, dict) else None
    rt = quality.get("redteam") if isinstance(quality, dict) else None
    if ev:
        A(f"- 证据充分性审查：{'完成' if ev.get('ok') else '部分失败'}（模型 `{ev.get('model')}`；"
          f"{(ev.get('errors') or ['无'])[0] if not ev.get('ok') else '无异常'}）")
    else:
        A("- 证据充分性审查：未执行（未运行 quality_pass）")
    if rt:
        A(f"- 反向审计：{'完成' if rt.get('ok') else '失败'}（模型 `{rt.get('model')}`；"
          f"异议 {rt.get('objections', 0)} 条）")
    else:
        A("- 反向审计：未执行（未运行 quality_pass）")
    errs = [(r.get("name"), e) for r in records for e in r.get("errors", [])]
    A("- 执行异常 / 失败调用：" + ("无" if not errs else ""))
    for nm, e in errs:
        A(f"  - [{_cell(nm)}] {_cell(str(e))[:160]}")
    A("")

    # ===== 5. 分维度评价与风险评级 =====
    A("## 5. 分维度评价与风险评级\n")
    A("| 审计视角 | 风险评级 | 主要依据（校准后） | 代表发现（票数最高） |")
    A("|---|---|---|---|")
    for row in stats["rows"]:
        r = row["r"]
        rtg = _rating(row["p0c"], row["p"]["P0"], row["p1c"], row["p"]["P1"])
        fs = sorted(r.get("findings", []), key=lambda f: (-f.get("votes", 0), f.get("page", 0)))
        rep = "—"
        if fs:
            f0 = fs[0]
            rep = (f"第{f0['page']}页 {effective_severity(f0)}「{_cell(f0['anchor'])[:30]}」"
                   f"（{_vote_label(f0)}）")
        basis = (f"P0 {row['p']['P0']}（强共识 {row['p0c']}）、P1 {row['p']['P1']}、"
                 f"待核 {row['pending']}、锚点未核 {row['af']}")
        A(f"| {_cell(r.get('name'))} | **{rtg}** | {basis} | {rep} |")
    A("")
    A(f"**总体风险评级：{overall_rating}**。\n")

    # ===== 6. 问题清单 =====
    def _findings_section(title: str, sev: str):
        num = {"P0": "1", "P1": "2", "P2": "3"}[sev]
        A(f"### 6.{num} {title}\n")
        sel = [it for it in items if effective_severity(it[2]) == sev]
        sel.sort(key=lambda it: (-it[2].get("votes", 0), it[2].get("page", 0)))
        if not sel:
            A("（无）\n")
            return
        A("| 编号 | 视角 | 页 | 原文锚点（逐字） | 为何不能接受 | 建议问法 / 要求交付 | 票数 | 锚点 | 证据 | 初判→校准 |")
        A("|---|---|---|---|---|---|---|---|---|---|")
        for fid, pname, f in sel:
            A(f"| {fid} | {_cell(pname)} | {f['page']} | {_anchor_cell(f['anchor'])} | "
              f"{_cell(f.get('why'))} | {_cell(f.get('ask'))} | {_vote_label(f)} | {_anchor_state(f)} | "
              f"{_suff_label(f)} | {_sev_label(f)} |")
        A("")

    A("## 6. 问题清单（发现总表 · 按校准后生效级别）\n")
    _findings_section("P0 阻断项（不补齐不能批）", "P0")
    _findings_section("P1 推广前必须补齐", "P1")
    _findings_section("P2 材料质量 / 表述", "P2")

    # ===== 7. 证据充分性与风险分级校准 =====
    A("## 7. 证据充分性与风险分级校准\n")
    A("> 解决“原文存在 ≠ 结论成立”和“票数决定级别”两个问题：证据是否充分由独立证据审查模型判定；"
      "级别由确定性规则算出，票数只作共识度。\n")
    A("**证据充分性**（每视角独立审查，模型 ≠ 主审 ≠ 复核）：`sufficient` 原文足以直接支撑结论；"
      "`partial` 仅部分支撑或需补充；`insufficient` 不足以支撑 → 降级“待核”。\n")
    A("**风险校准四维**：业务影响（高/中/低）× 发生可能性（高/中/低）× 现有控制（缺失/部分/具备）"
      f"｜决策阶段基准：{config.get('decision_stage', '未配置')}。\n")
    A("**校准规则（确定性）**：影响高+控制缺失→P0；影响高+控制部分+可能性高→P0；影响高（其余）→P1；"
      "影响中+控制缺失/部分→P1；影响中（其余）→P2；影响低→P2；`partial` 且判 P0 → 降 P1；`insufficient` → 待核。\n")
    A("### 7.1 分视角校准结果\n")
    A("| 审计视角 | 初判 P0/P1/P2 | 校准后 P0/P1/P2/待核 | 证据 充分/部分/不足 | 异议 / P0降待核 |")
    A("|---|---|---|---|---|")
    for row in stats["rows"]:
        r = row["r"]
        A(f"| {_cell(r.get('name'))} | {row['mp']['P0']} / {row['mp']['P1']} / {row['mp']['P2']} | "
          f"{row['p']['P0']} / {row['p']['P1']} / {row['p']['P2']} / {row['pending']} | "
          f"{row['suff']['sufficient']} / {row['suff']['partial']} / {row['suff']['insufficient']} | "
          f"{row['objections']} / {row['disputed']} |")
    A("")
    A(f"**合计**：初判 P0 {tot['model_P0']} → 校准后 P0 {tot['P0']}（P1 {tot['P1']}、P2 {tot['P2']}、待核 {tot['pending']}）；"
      f"证据充分 {tot['suff']['sufficient']} / 部分 {tot['suff']['partial']} / 不足 {tot['suff']['insufficient']}。\n")

    adj = []
    for fid, pname, f in items:
        sv = f.get("sufficiency")
        init = f.get("severity_model") or f.get("severity")
        eff = effective_severity(f)
        changed = (init != eff) or (sv in ("partial", "insufficient"))
        if changed:
            adj.append((fid, pname, f, init, eff, sv))
    A("### 7.2 级别调整 / 证据未达充分的发现\n")
    if not adj:
        A("（无）\n")
    else:
        A("| 编号 | 视角 | 页 | 初判 | 生效 | 证据 | 缺失证据 / 说明 |")
        A("|---|---|---|---|---|---|---|")
        for fid, pname, f, init, eff, sv in adj[:60]:
            cal = f.get("calibration") or {}
            note = f.get("missing_evidence") or cal.get("note") or ""
            A(f"| {fid} | {_cell(pname)} | {f['page']} | {init or '—'} | {eff} | {_suff_label(f)} | {_cell(note)[:70]} |")
        if len(adj) > 60:
            A(f"\n> 仅列前 60 条，共 {len(adj)} 条（完整见 `findings.json`）。")
        A("")

    # ===== 8. 反向审计意见 =====
    A("## 8. 反向审计意见（红队 / 反方异议）\n")
    A("> 红队专门找既有结论中的事实错误、过度推断、反例；有异议的 P0 生效级别降为“待核”，交人工裁决。\n")
    objections = []
    for fid, pname, f in items:
        for o in f.get("redteam", []) or []:
            objections.append((fid, pname, f, o))
    if not objections:
        A("本次反向审计未提出有效异议（或未执行反向审计）。\n")
    else:
        A(f"**共 {len(objections)} 条异议，涉及 {tot['objections']} 条发现；其中 P0 降为待核 {tot['disputed']} 条。**\n")
        A("| 目标编号 | 视角 | 类型 | 异议 | 修正建议 | 目标页 |")
        A("|---|---|---|---|---|---|")
        for fid, pname, f, o in objections:
            A(f"| {fid} | {_cell(pname)} | {_cell(o.get('type'))} | {_cell(o.get('objection'))} | "
              f"{_cell(o.get('fix'))} | {f.get('page')} |")
        A("")

    # ===== 9. 待核项 =====
    A("## 9. 待核项（人工复核清单）\n")
    pend_items = []
    for fid, pname, f in items:
        reasons = []
        if not f.get("anchor_ok"):
            reasons.append("锚点未核")
        if f.get("sufficiency") == "insufficient":
            reasons.append("证据不足")
        if f.get("disputed"):
            reasons.append("反方异议")
        if reasons:
            pend_items.append((fid, pname, f, "、".join(reasons)))
    if not pend_items:
        A("无。\n")
    else:
        A("> 以下发现存在未核事项，**不得当作已确认事实使用**，需人工复核。\n")
        A("| 编号 | 视角 | 页 | 原文锚点 | 原因 | 说明 |")
        A("|---|---|---|---|---|---|")
        for fid, pname, f, reason in pend_items:
            loc = (f"定位页 {f.get('anchor_page')}" if f.get("anchor_page") else "未定位")
            cal = f.get("calibration") or {}
            extra = f.get("missing_evidence") or cal.get("note") or ""
            if not extra and f.get("redteam"):
                extra = f["redteam"][0].get("objection", "")
            A(f"| {fid} | {_cell(pname)} | {f['page']} | {_anchor_cell(f['anchor'])} | {reason} | "
              f"{_cell(loc + ('；' + extra if extra else ''))[:80]} |")
        A("")

    # ===== 10. 整改要求与建议 =====
    A("## 10. 整改要求与建议\n")
    p0_cons = [it for it in items if effective_severity(it[2]) == "P0" and it[2].get("consensus")]
    A(f"1. **阻断级整改（P0，强共识 {len(p0_cons)} 项，P0 合计 {tot['P0']} 项）**：逐项闭环后方可进入复审。")
    for fid, pname, f in p0_cons[:15]:
        A(f"   - [{fid}]（{_cell(pname)}，第{f['page']}页）{_cell(f.get('ask') or f.get('why'))}")
    A(f"2. **推广前补齐（P1 {tot['P1']} 项，其中强共识 {tot['p1_cons']} 项）**：按 §6.2 逐项要求交付。")
    A(f"3. **待核项人工复核（{len(pend_items)} 项，锚点未核/证据不足/反方异议）**：按 §9 清单逐条回原图/原页确认，"
      "不得直接作为事实；反方异议的 P0 须人工裁决后恢复级别。")
    A(f"4. **证据不足项补证**：按 §7.2 清单要求乙方补充可核验材料（资质编号、合同条款、测试报告等）。")
    A("5. **复审触发**：P0 项全部闭环并经复核通过；待核项清零；重新执行本流水线产出新版本报告。\n")

    # ===== 11. 审计局限与声明 =====
    A("## 11. 审计局限与声明\n")
    A("- 本报告为**基于被审计材料纸面内容的文档审计**；未做现场核查、未做渗透测试、未做代码审计、未核验证照原件。")
    A(f"- 覆盖方式：文本层 {n_pages}/{n_pages} 页；识图仅覆盖 {'、'.join(map(str, vision_pages)) if vision_pages else '无'}，其余页面未读图面细节。")
    A("- 模型发现与复核均为**辅助审查意见**：票数反映模型间一致性，不等于客观真值；"
      "单模型独有项仅作线索；反向审计同样受模型盲区限制。")
    A("- 风险校准的“影响/可能性/控制”为主观判断，规则透明可复算，但不等于客观真值。")
    A("- 待核项（见 §9）不得当作已确认事实。")
    A("- 审计执行受平台 5 小时额度约束，失败调用已按实记录（见 §4）。")
    A("- 本报告不构成法律意见或合同意见；整改/签约前须经法务、采购、安全复核。\n")

    # ===== 12. 附录 =====
    A("## 12. 附录\n")
    A("### 附录 A 术语表\n")
    A("| 术语 | 含义 |")
    A("|---|---|")
    for k, v in TERMS:
        A(f"| {k} | {v} |")
    A("")
    A("### 附录 B 规则检查（零模型）结果\n")
    A(f"- **全篇 0 命中（未见 = 证据）**：{'、'.join(w for _, w in kw_zero) if kw_zero else '无'}")
    A(f"- **有命中**：{'；'.join(f'{w}×{c}' for _, w, c in kw_hit[:40]) if kw_hit else '无'}")
    A(f"- 数字/日期抽取：数字 {len(rules.get('numbers', [])) if isinstance(rules, dict) else 0} 项、"
      f"日期 {len(rules.get('dates', [])) if isinstance(rules, dict) else 0} 项（明细见 `rules.json`）\n")
    A("### 附录 C 证据索引\n")
    A("| 证据 | 位置 / 说明 |")
    A("|---|---|")
    A(f"| 底稿清单（逐页指纹） | `{manifest_path}` |")
    A(f"| 审计台账（JSONL） | `{state_dir / 'closeout.jsonl'}` |")
    A(f"| 全量发现 | `{state_dir / 'findings.json'}` |")
    A(f"| 质量补审结果 | `{state_dir / 'quality.json'}` |")
    A(f"| 模型原始产物 | `{state_dir / 'artifacts'}/`（{art_n} 个文件） |")
    A(f"| 规则检查结果 | `{state_dir / 'rules.json'}` |")
    A(f"| 配置快照 | `{config_path}` |")
    A("")
    A("### 附录 D 本报告自审（报告自身可审计性）\n")
    A("- **生成方式**：本报告由 `audit/report.py` 自动生成，非人工撰写；仅使用 `state/` 下底稿、台账、产物、规则检查、findings、quality 作为输入。")
    A("- **可复算**：`python audit/report.py --manuscript audit/state/manuscript/manifest.json --state audit/state --config audit/perspectives.json` 可原样重算。")
    A("- **质量补审可复算**：`python audit/quality_pass.py --manuscript audit/state/manuscript/manifest.json --state audit/state --config audit/perspectives.json`。")
    A("- **契约自验收**：`python audit/acceptance.py`（离线用例）。")
    A("- **指纹巡检**：`python audit/stale.py --manuscript audit/state/manuscript/manifest.json`（PDF 变 → STALE）。")
    A("- **防篡改**：同目录输出 `report.sha256` 记录本报告内容指纹，可校验报告是否被改动。")
    A("- **发现→证据链**：每条发现均带 页号 + 逐字锚点 + 票数 + 锚点核验 + 证据充分性 + 校准级别；原始结论在 `artifacts/` 可回查。")
    A("")

    # ===== 签发 =====
    A("## 签发与复核\n")
    A("| 角色 | 姓名 | 日期 |")
    A("|---|---|---|")
    A("| 审计人（执行） | ＿＿＿＿ | ＿＿＿＿ |")
    A("| 复核人 | ＿＿＿＿ | ＿＿＿＿ |")
    A("| 签发人 | ＿＿＿＿ | ＿＿＿＿ |")
    A("")
    A(f"> 报告编号 {report_id}｜对象指纹 {digest[:16]}…｜生成时间 {now_iso()}\n")

    return "\n".join(L)


def write_report(manifest_path, state_dir, config_path, records=None) -> Path:
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    text = build_report(manifest_path, state_dir, config_path, records)
    data = text.encode("utf-8")
    out = state_dir / "report.md"
    out.write_bytes(data)
    (state_dir / "report.sha256").write_text(hashlib.sha256(data).hexdigest() + "\n",
                                             encoding="utf-8")
    # 领导一页纸单独文件
    exec_text = build_executive(manifest_path, state_dir, config_path, records)
    (state_dir / "executive_summary.md").write_bytes(exec_text.encode("utf-8"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="从 state 生成专业审计报告（不调模型）")
    ap.add_argument("--manuscript", required=True, help="manifest.json 路径")
    ap.add_argument("--state", required=True, help="state 目录")
    ap.add_argument("--config", required=True, help="perspectives.json")
    args = ap.parse_args()
    mp = Path(args.manuscript)
    if not mp.exists():
        print(f"ERROR manifest not found: {mp}", file=sys.stderr)
        return 2
    out = write_report(mp, args.state, args.config)
    print(f"REPORT {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())