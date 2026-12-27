---
name: audit-report
description: 对 PDF 方案做甲方视角多模型审计——拆页做底稿→规则检查→多审计视角主审并行→复核模型逐条核锚点→台账绑页指纹。用在"审计结论要有对应被审计内容、能回查、防假绿"的场景。
---

# 方案审计（audit-report-kit）

本 skill 指向项目内 `audit/` 的实现。目标不是多抓问题，是**每条结论都能锚回原文**：
finding 必须带 `page + 逐字 anchor`，锚点做确定性定位 + 复核模型双检，页指纹变化旧结论自动失效。

## 什么时候用

- 用户要对一份 PDF 方案/汇报出甲方视角审计报告；
- 需要"结论有对应被审计内容"、可回查、多模型分视角审。

## 流程（不要跳步）

1. **拆页做底稿**（零模型）
   ```bash
   python audit/pages.py --pdf <文件.pdf> --out audit/state/manuscript
   ```

2. **识图**（多模态模型，图页→描述稿文本；文本层已覆盖可跳过）
   ```bash
   python audit/vision.py --manuscript audit/state/manuscript/manifest.json \
     --model coding-plan/doubao-seed-2-1-lite-260915
   ```

3. **规则检查**（零模型：关键词 0 命中 + 数字/日期抽取）
   ```bash
   python audit/rules_check.py --manuscript audit/state/manuscript/manifest.json \
     --out audit/state/rules.json
   ```

4. **多视角 × 多模型主审 + 复核 + 台账 + 自动生成报告**
   ```bash
   python audit/runner.py --manuscript audit/state/manuscript/manifest.json \
     --config audit/perspectives.json
   ```
   每个审计视角由 3 个模型对同一份材料同一 rubric 独立出稿 → 按票数交叉验证（≥2 票=强共识）→ 锚点定位 → 独立复核 → 台账 → `report.py` 生成专业审计报告。

5. **质量补审：证据充分性审查 + 风险分级校准 + 反向审计（红队）**
   ```bash
   python audit/quality_pass.py --manuscript audit/state/manuscript/manifest.json \
     --state audit/state --config audit/perspectives.json
   ```
   独立证据审查模型判 `sufficient/partial/insufficient` 并给 影响/可能性/控制 字段；级别由确定性规则算（票数不参与）；
   红队专门找事实错误/过度推断/反例，有异议的 P0 降为待核。跑完自动重生成报告。

6. **（可选）从已有 state 重新生成专业审计报告 + 领导一页纸（不调模型）**
   ```bash
   python audit/report.py --manuscript audit/state/manuscript/manifest.json \
     --state audit/state --config audit/perspectives.json
   ```
   产出 `state/report.md`（专业版）与 `state/executive_summary.md`（决策者一页纸）。

7. **巡检（交付前）**：`python audit/stale.py --manuscript ...`，指纹变 → STALE。

## 契约红线（不可改）

- 每条 finding 必须有 `page` + 逐字 `anchor`，缺一 → 丢弃；去重后每视角最多 8 条。
- 反刷绿门顺序：closeout_self_mark → same_model → no_artifacts → child_failed → sha_mismatch。
- 复核模型必须 ≠ 主审模型；`independent=true` 只能由 runner 依据证据写，禁止手工改台账。

## 自验收

```bash
python audit/acceptance.py     # 末行 SUMMARY fail=0 才算契约对齐
```
