#!/usr/bin/env python3
"""自验收：用离线用例验证契约本身（不调真实模型）。

覆盖：
    - normalize_findings 不变量（缺 anchor/page 丢弃、去重、上限 8、P0/P1 → passed=false）
    - locate_anchor 锚点定位（逐字命中 / 页码不一致 / 编造原文）
    - judge 五条反刷绿门 + 短路顺序
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract  # noqa: E402
from contract import normalize_findings, locate_anchor, judge, cross_validate, clean_page_text  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")


def test_normalize() -> int:
    cases = [
        ("drop_missing_anchor", {"findings": [{"page": 1, "severity": "P0"}]}, 0, False),
        ("drop_missing_page", {"findings": [{"anchor": "x" * 8, "severity": "P0"}]}, 0, False),
        ("drop_nonint_page", {"findings": [{"anchor": "x" * 8, "page": "2", "severity": "P0"}]}, 0, False),
        ("blocking_p0", {"findings": [{"anchor": "x" * 8, "page": 2, "severity": "P0"}]}, 1, False),
        ("p2_not_blocking", {"findings": [{"anchor": "x" * 8, "page": 2, "severity": "P2"}]}, 1, True),
        ("dedupe_same_anchor", {"findings": [
            {"anchor": "同一句话" * 4, "page": 2, "severity": "P1"},
            {"anchor": "同一句话" * 4, "page": 2, "severity": "P0"}]}, 1, False),
        ("cap_eight", {"findings": [{"anchor": f"问题{i}" * 4, "page": 2, "severity": "P2"}
                                    for i in range(12)]}, 8, True),
    ]
    fail = 0
    for name, raw, want_n, want_passed in cases:
        got = normalize_findings(raw)
        ok = len(got["findings"]) == want_n and got["passed"] == want_passed
        print(f"{'PASS' if ok else 'FAIL'} normalize:{name} n={len(got['findings'])} passed={got['passed']}")
        fail += 0 if ok else 1
    return fail


def test_locate() -> int:
    pages = {
        1: "本页写明：数据严格不用于训练。",
        2: "第2页：推理可在域内进行。",
    }
    cases = [
        ("verbatim_page1", "数据严格不用于训练", 1, 1.0),
        ("verbatim_page2", "推理可在域内进行", 2, 1.0),
        # anchor 真实在第 1 页：locate 应返回真实位置（页码错配由 runner 比对 claimed page 判）
        ("true_location_page1", "数据严格不用于训练", 1, 1.0),
        ("too_short", "数据", None, 0.0),
    ]
    fail = 0
    for name, anchor, want_page, want_ratio in cases:
        page, ratio = locate_anchor(anchor, pages)
        ok = page == want_page and abs(ratio - want_ratio) < 1e-6
        print(f"{'PASS' if ok else 'FAIL'} locate:{name} page={page} ratio={ratio}")
        fail += 0 if ok else 1
    # 编造原文：应判"未找到"（page=None，ratio < MIN_LOCATE）
    page, ratio = locate_anchor("本页声称已经通过等保三级测评", pages)
    ok = page is None and ratio < contract.MIN_LOCATE
    print(f"{'PASS' if ok else 'FAIL'} locate:fabricated page={page} ratio={ratio}")
    fail += 0 if ok else 1
    return fail


def test_judge() -> int:
    valid = {
        "by": "runner", "self_marked": False, "author_model": "m-a", "reviewer_model": "m-b",
        "body_ok": True, "artifacts": ["x.json"], "child_failed": False,
        "sha_before": "a" * 64, "sha_after": "a" * 64,
    }
    cases = [
        ("pass", valid, True, None),
        ("self_mark", {**valid, "self_marked": True}, False, "closeout_self_mark"),
        ("by_not_runner", {**valid, "by": "someone"}, False, "closeout_self_mark"),
        ("same_model", {**valid, "reviewer_model": "m-a"}, False, "same_model"),
        ("same_model_in_list", {**valid, "author_models": ["m-a", "m-c"], "reviewer_model": "m-c"},
         False, "same_model"),
        ("list_all_distinct_pass", {**valid, "author_models": ["m-a", "m-c"], "reviewer_model": "m-b"},
         True, None),
        ("no_artifacts", {**valid, "artifacts": []}, False, "no_artifacts"),
        ("child_failed", {**valid, "child_failed": True}, False, "child_failed"),
        ("sha_mismatch", {**valid, "sha_after": "b" * 64}, False, "sha_mismatch"),
        ("short_circuit_self_before_same", {**valid, "self_marked": True, "reviewer_model": "m-a"},
         False, "closeout_self_mark"),
        ("short_circuit_same_before_noart", {**valid, "reviewer_model": "m-a", "artifacts": []},
         False, "same_model"),
        ("short_circuit_noart_before_child", {**valid, "artifacts": [], "child_failed": True},
         False, "no_artifacts"),
        ("short_circuit_child_before_sha", {**valid, "child_failed": True, "sha_after": "b" * 64},
         False, "child_failed"),
    ]
    fail = 0
    for name, record, want_ind, want_reason in cases:
        got_ind, got_reason = judge(record)
        ok = got_ind == want_ind and got_reason == want_reason
        print(f"{'PASS' if ok else 'FAIL'} judge:{name} independent={got_ind} reason={got_reason}")
        fail += 0 if ok else 1
    return fail


def test_cross_validate() -> int:
    fail = 0
    r = cross_validate({
        "m1": [{"page": 1, "anchor": "数据严格不用于训练", "severity": "P1", "why": "", "ask": ""}],
        "m2": [{"page": 1, "anchor": "数据严格不用于训练", "severity": "P1", "why": "", "ask": ""}],
    }, 2)
    ok = len(r) == 1 and r[0]["votes"] == 2 and r[0]["consensus"] is True
    print(f"{'PASS' if ok else 'FAIL'} xval:two_agree n={len(r)} votes={r[0]['votes'] if r else 'n/a'}")
    fail += 0 if ok else 1

    r = cross_validate({
        "m1": [{"page": 1, "anchor": "数据严格不用于训练", "severity": "P1", "why": "", "ask": ""}],
    }, 2)
    ok = len(r) == 1 and r[0]["votes"] == 1 and r[0]["consensus"] is False
    print(f"{'PASS' if ok else 'FAIL'} xval:single votes={r[0]['votes'] if r else 'n/a'}")
    fail += 0 if ok else 1

    r = cross_validate({
        "m1": [{"page": 1, "anchor": "数据严格不用于训练", "severity": "P1", "why": "", "ask": ""}],
        "m2": [{"page": 2, "anchor": "单价报价SLA均未给出", "severity": "P0", "why": "", "ask": ""}],
    }, 2)
    ok = len(r) == 2 and all(x["votes"] == 1 for x in r)
    print(f"{'PASS' if ok else 'FAIL'} xval:distinct n={len(r)}")
    fail += 0 if ok else 1

    r = cross_validate({
        "m1": [{"page": 1, "anchor": "数据严格不用于训练", "severity": "P1", "why": "", "ask": ""}],
        "m2": [{"page": 1, "anchor": "数据严格不用于训练。", "severity": "P1", "why": "", "ask": ""}],
    }, 2)
    ok = len(r) == 1 and r[0]["votes"] == 2
    print(f"{'PASS' if ok else 'FAIL'} xval:similar n={len(r)} votes={r[0]['votes'] if r else 'n/a'}")
    fail += 0 if ok else 1
    return fail


def test_clean_page() -> int:
    cases = [
        ("strip_leading_digits", "26\n试点方案核心架构\n正文", "试点方案核心架构\n正文"),
        ("strip_trailing_digits", "标题内容\n42", "标题内容"),
        ("strip_footer_line", "页脚页码为26。\n核心设计逻辑", "核心设计逻辑"),
    ]
    fail = 0
    for name, raw, want in cases:
        got = clean_page_text(raw)
        ok = got == want
        print(f"{'PASS' if ok else 'FAIL'} clean:{name}")
        fail += 0 if ok else 1
    return fail


def main() -> int:
    total_fail = (test_normalize() + test_locate() + test_judge()
                  + test_cross_validate() + test_clean_page())
    print(f"SUMMARY fail={total_fail}")
    return 1 if total_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
