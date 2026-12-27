---
description: 对 PDF 方案做甲方视角多模型审计（拆页→规则检查→多视角主审→锚点复核→台账）
---

按顺序执行：

1. 拆页做底稿
   ```bash
   python audit/pages.py --pdf <PDF路径> --out audit/state/manuscript
   ```

2. 识图（图页转描述稿，可选）
   ```bash
   python audit/vision.py --manuscript audit/state/manuscript/manifest.json --model coding-plan/doubao-seed-2-1-lite-260915
   ```

3. 规则检查（零模型）
   ```bash
   python audit/rules_check.py --manuscript audit/state/manuscript/manifest.json --out audit/state/rules.json
   ```

4. 多视角 × 多模型交叉验证主审 + 复核 + 台账 + 自动生成报告
   ```bash
   python audit/runner.py --manuscript audit/state/manuscript/manifest.json --config audit/perspectives.json
   ```

5. 质量补审：证据充分性审查 + 风险分级校准 + 反向审计（红队）
   ```bash
   python audit/quality_pass.py --manuscript audit/state/manuscript/manifest.json --state audit/state --config audit/perspectives.json
   ```

6. （可选）从已有 state 重新生成专业审计报告 + 领导一页纸（不调模型）
   ```bash
   python audit/report.py --manuscript audit/state/manuscript/manifest.json --state audit/state --config audit/perspectives.json
   ```

7. 巡检指纹
   ```bash
   python audit/stale.py --manuscript audit/state/manuscript/manifest.json
   ```

产物在 `audit/state/`：`report.md`（专业审计报告：封面/决策者一页纸/结论/方法论/执行/评级/清单/证据充分性与校准/反向审计/待核/整改/局限/附录/签发）+ `executive_summary.md`（决策者一页纸）+ `report.sha256`（报告内容指纹）、`quality.json`（质量补审结果）、`findings.json`（全量发现）、`closeout.jsonl`（台账）、`artifacts/`（各模型原始结论）。

契约红线见 `audit/` 各文件注释；自验收 `python audit/acceptance.py` 须 `fail=0`。
