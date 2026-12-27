#!/usr/bin/env python3
"""输出契约 + 解析 + 锚点定位 —— 审计流水线的"可复算"核心。

核心不变量（对应 code-review-kit 的"输出 JSON 不变量"）：
    - 每条发现必须带 page（物理页号）与 anchor（逐字摘句）；缺任一 → 丢弃（no_anchor）。
    - 去重键 sha256(b"anchor\\0" + anchor)[:16]，去重后最多 8 条。
    - severity ∈ P0/P1/P2/suggestion；存在 P0/P1 → passed=false。
锚点定位（确定性，不调模型）：把 finding 的 anchor 在底稿里定位到真实页码，
    用来把"编页码 / 编原文 / 断章取义"在进报告前拦掉。
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import datetime

SEVERITIES = ("P0", "P1", "P2", "suggestion")
BLOCKING = ("P0", "P1")
CATEGORIES = ("commercial", "compliance", "security", "data", "architecture",
              "delivery", "evidence", "logic", "suggestion")
MAX_FINDINGS = 8
MIN_ANCHOR = 6          # 少于这个长度的 anchor 无法可靠定位，判失败
ANCHOR_OK_RATIO = 0.8   # 锚点定位"可信"阈值
MIN_LOCATE = 0.5        # 低于此值视为"未找到"（编造原文）

OUTPUT_CONTRACT = """输出格式（严格 JSON，不要解释、不要 Markdown 代码块）：
{"findings": [
  {"page": 27,
   "anchor": "逐字引自底稿的原文摘句",
   "severity": "P0|P1|P2|suggestion",
   "why": "为什么甲方不能接受（一句话，落到决策影响）",
   "ask": "要求乙方交付/追问的一句话"}
]}
规则：
- 每条发现必须给 page（PDF 物理页号，整数）与 anchor（逐字摘自底稿，不得改写、不得编造）；
- severity：P0=补齐才能批；P1=推广前补齐；P2=材料质量；suggestion=建议；
- 同一问题只报一次，去重后最多 8 条；没有发现时 findings=[]；
- 只报有原文依据的问题，禁止写"领先/成熟/闭环"这类无锚定的空话。"""


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def dedupe_key(text: str) -> str:
    return hashlib.sha256(b"anchor\0" + text.encode("utf-8")).hexdigest()[:16]


def sanitize(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", value)[:72]
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]
    return f"{safe}_{digest}" if safe else digest


def norm(s: str) -> str:
    """归一化：去引号与空白，用于锚点匹配。"""
    s = s.replace("「", "").replace("」", "")
    s = s.replace("“", "").replace("”", "").replace("‘", "").replace("’", "")
    s = s.replace('"', '').replace("'", "")
    s = s.replace("\u3000", "")
    return re.sub(r"\s+", "", s)


_PAGE_NO_RE = re.compile(r"^\s*\d{1,3}\s*$")

SUFFICIENCY_LEVELS = ("sufficient", "partial", "insufficient")


def calibrate_severity(sufficiency: str | None, impact: str | None,
                       control: str | None, likelihood: str | None) -> str:
    """确定性风险分级（票数不参与；仅由证据充分性 + 业务影响 + 现有控制 + 可能性 决定）。

    规则（写入报告方法论）：
      - 证据不足 insufficient / 字段缺失 → 待核
      - 影响高 + 控制缺失 → P0
      - 影响高 + 控制部分 + 可能性高 → P0
      - 影响高（其余）→ P1
      - 影响中 + 控制缺失/部分 → P1
      - 影响中（其余）→ P2
      - 影响低 → P2
      - sufficiency=partial 且判为 P0 → 降为 P1（证据仅部分支撑，不得单列为 P0）
    """
    suff = (sufficiency or "").strip().lower()
    imp = (impact or "").strip()
    ctl = (control or "").strip()
    lik = (likelihood or "").strip()
    if suff == "insufficient":
        return "待核"
    if suff not in ("sufficient", "partial"):
        return "待核"
    if imp not in ("高", "中", "低") or ctl not in ("缺失", "部分", "具备"):
        return "待核"
    if imp == "高" and ctl == "缺失":
        sev = "P0"
    elif imp == "高" and ctl == "部分" and lik == "高":
        sev = "P0"
    elif imp == "高":
        sev = "P1"
    elif imp == "中" and ctl in ("缺失", "部分"):
        sev = "P1"
    else:
        sev = "P2"
    if suff == "partial" and sev == "P0":
        sev = "P1"
    return sev


def effective_severity(f: dict) -> str:
    """报告统计用的"生效级别"：锚点未核 / 证据不足 / 反方异议(P0) → 待核；否则用校准或初判级别。"""
    if f.get("anchor_ok") is False:
        return "待核"
    s = f.get("calibrated_severity") or f.get("severity") or "P2"
    if s == "suggestion":
        return "P2"
    if f.get("disputed") and s == "P0":
        return "待核"
    return s


def clean_page_text(text: str) -> str:
    """剥离材料页脚/页眉的页码行，避免模型被页脚跳号带偏页号归因。

    - 去首尾的纯数字行（页脚页码，材料物理页序与页脚不一致，页脚是硬伤不是定位依据）；
    - 去识图描述里的「页脚页码为X」报告行。
    """
    lines = text.splitlines()
    while lines and _PAGE_NO_RE.match(lines[0]):
        lines.pop(0)
    while lines and _PAGE_NO_RE.match(lines[-1]):
        lines.pop()
    lines = [ln for ln in lines if not ln.startswith("页脚页码")]
    return "\n".join(lines)


def normalize_findings(raw) -> dict:
    """强制输出不变量，返回 {passed, findings, error}。"""
    if not isinstance(raw, dict):
        return {"passed": False, "findings": [], "error": "verdict not an object"}
    raw_list = raw.get("findings", [])
    if not isinstance(raw_list, list):
        return {"passed": False, "findings": [], "error": "findings not a list"}
    findings: list[dict] = []
    passed = True
    dropped = 0
    seen: set[str] = set()
    for item in raw_list:
        if not isinstance(item, dict):
            dropped += 1
            continue
        anchor = str(item.get("anchor") or "").strip()
        page = item.get("page")
        if not anchor or not isinstance(page, int) or page < 1:
            dropped += 1  # no_anchor：不能静默丢弃后仍判通过
            continue
        severity = str(item.get("severity") or "suggestion").strip()
        if severity not in SEVERITIES:
            severity = "suggestion"
        category = str(item.get("category") or "suggestion").strip().lower()
        if category not in CATEGORIES:
            category = "suggestion"
        key = dedupe_key(anchor)
        if key in seen:
            continue
        seen.add(key)
        findings.append({
            "page": page,
            "anchor": anchor,
            "severity": severity,
            "category": category,
            "why": str(item.get("why") or "").strip(),
            "ask": str(item.get("ask") or "").strip(),
        })
        if severity in BLOCKING:
            passed = False
    return {"passed": passed and dropped == 0, "findings": findings[:MAX_FINDINGS],
            "dropped": dropped}


def parse_verdict(text: str) -> dict | None:
    if not text or not text.strip():
        return None
    body = text.strip()
    fence = re.match(r"^```[a-zA-Z0-9_-]*\s*", body)
    if fence:
        body = body[fence.end():].strip()
    if body.endswith("```"):
        body = body[:-3].rstrip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        raw = json.loads(body[start:end + 1])
    except (json.JSONDecodeError, RecursionError):
        return None
    if not isinstance(raw, dict):
        return None
    return normalize_findings(raw)


def _match_ratio(anchor_n: str, text_n: str) -> float:
    if not anchor_n:
        return 0.0
    if anchor_n in text_n:
        return 1.0
    sm = difflib.SequenceMatcher(None, anchor_n, text_n, autojunk=False)
    m = sm.find_longest_match(0, len(anchor_n), 0, len(text_n))
    return m.size / len(anchor_n)


def locate_anchor(anchor: str, pages: dict[int, str]) -> tuple[int | None, float]:
    """在底稿里定位 anchor，返回 (最匹配页码, 匹配度)。匹配度 < MIN_LOCATE 判"未找到"。"""
    anchor_n = norm(anchor)
    if len(anchor_n) < MIN_ANCHOR:
        return None, 0.0
    best_page, best_ratio = None, 0.0
    for page, text in pages.items():
        ratio = _match_ratio(anchor_n, norm(text))
        if ratio > best_ratio:
            best_page, best_ratio = page, ratio
    if best_ratio < MIN_LOCATE:
        return None, round(best_ratio, 3)
    return best_page, round(best_ratio, 3)


def _anchor_similar(a1: str, a2: str) -> float:
    """两个 anchor 的相似度（对称 Dice 系数），用于跨模型交叉验证聚类。"""
    n1, n2 = norm(a1), norm(a2)
    if not n1 or not n2:
        return 0.0
    if n1 in n2 or n2 in n1:
        return 1.0
    sm = difflib.SequenceMatcher(None, n1, n2, autojunk=False)
    m = sm.find_longest_match(0, len(n1), 0, len(n2))
    return 2.0 * m.size / (len(n1) + len(n2))


def cross_validate(models_findings: dict[str, list[dict]], min_votes: int = 2) -> list[dict]:
    """跨模型交叉验证：把多个模型对同一份材料的 findings 按 (页 + 锚点相似) 聚类。
    票数 = 命中该问题的不同模型数；≥min_votes 为强共识，其余标"单模型独有"。"""
    clusters: list[dict] = []
    for model, findings in models_findings.items():
        for f in findings:
            page = f["page"]
            placed = False
            for cl in clusters:
                if cl["page"] != page:
                    continue
                if _anchor_similar(f["anchor"], cl["rep"]["anchor"]) >= 0.5:
                    cl["items"].append((model, f))
                    if SEVERITIES.index(f["severity"]) < SEVERITIES.index(cl["rep"]["severity"]):
                        cl["rep"] = f
                    placed = True
                    break
            if not placed:
                clusters.append({"page": page, "rep": f, "items": [(model, f)]})
    out: list[dict] = []
    for cl in clusters:
        models = sorted({m for m, _ in cl["items"]})
        item = dict(cl["rep"])
        item["votes"] = len(models)
        item["models"] = models
        item["consensus"] = len(models) >= min_votes
        out.append(item)
    out.sort(key=lambda x: (-x["votes"], SEVERITIES.index(x["severity"])))
    return out


def judge(record: dict) -> tuple[bool, str | None]:
    """反刷绿门（顺序短路）。reason 码：
    closeout_self_mark → same_model → no_artifacts → child_failed → sha_mismatch
    """
    if not isinstance(record, dict):
        return False, "closeout_self_mark"
    if record.get("self_marked") or record.get("by") not in ("runner", "audit-report-runner"):
        return False, "closeout_self_mark"
    authors: list[str] = []
    if isinstance(record.get("author_models"), list):
        authors = [str(m).strip().casefold() for m in record["author_models"] if isinstance(m, str)]
    elif record.get("author_model"):
        authors = [str(record["author_model"]).strip().casefold()]
    reviewer = (record.get("reviewer_model") or "").strip().casefold()
    if not authors or not reviewer or reviewer in authors:
        return False, "same_model"
    artifacts = record.get("artifacts")
    if record.get("body_ok") is not True or not isinstance(artifacts, list) or not artifacts:
        return False, "no_artifacts"
    if record.get("child_failed") is not False:
        return False, "child_failed"
    sha_b, sha_a = record.get("sha_before"), record.get("sha_after")
    if not (isinstance(sha_b, str) and isinstance(sha_a, str)
            and len(sha_b) == 64 and len(sha_a) == 64
            and sha_b.lower() == sha_a.lower()):
        return False, "sha_mismatch"
    return True, None
