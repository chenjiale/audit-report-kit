# audit-report-kit —— 甲方视角方案审计（多模型 · 锚点可查）

对 PDF 方案/汇报出甲方视角审计报告。借鉴 code-review-kit 的"证据链 + 反刷绿门"骨架，
把"审代码"换成"审方案"：**每条结论都锚回原文（page + 逐字摘句），锚点做确定性定位 + 复核模型双检，
页指纹变化旧结论自动 STALE。**

核心理念与 code-review-kit 一致：**不管"怎么判好坏"，只管"怎么证明你审过、结论没被编造"**。

## 与 code-review-kit 的对应

| code-review-kit | 本工程 |
|---|---|
| 文件 sha256 前后各一次 | 逐页指纹 sha256(文本层+渲染图)，绑定 PDF 真实内容 |
| 多模型作者臂 + 独立复审 | 6 个审计视角，每视角 3 个模型审同一份材料同一 rubric，按票数交叉验证（≥2 票=强共识）+ 1 个复核模型核锚点 |
| hygiene_check.py（AST/正则） | rules_check.py（关键词 0 命中 + 数字/日期抽取，零模型） |
| rubric.md 可替换 | rubric/*.md 六个视角清单 |
| 五条反刷绿门 | 同五门 + 锚点确定性定位（拦编页码/编原文） |

## 审计报告要素（report.py 生成）

封面元信息（报告编号/对象/指纹/日期/密级/结论）→ 结论摘要（总体结论+风险评级+核心发现）→
被审计对象与范围 → 审计依据与审查标准 → 审计方式与证据链 → 审计执行情况 → 分维度评价与风险评级 →
问题清单（P0/P1/P2，带页号/逐字锚点/票数/锚点核验）→ 待核项（人工复核清单）→ 整改要求与建议 →
审计局限与声明 → 附录（术语/规则检查/证据索引/本报告自审）→ 签发与复核。

**报告自身可审计**：自动生成、可原样复算、输出 `report.sha256`、每条发现可回溯到 `artifacts/` 原始产物、`acceptance.py` 契约自验收、`stale.py` 指纹巡检。

## 目录

```
audit-report-kit/
├─ .opencode/
│  ├─ skills/audit-report/SKILL.md
│  └─ commands/audit.md
└─ audit/
   ├─ pages.py         拆页做底稿 + 逐页指纹
   ├─ vision.py        识图：图页 → 描述稿文本（并行）
   ├─ rules_check.py   规则检查（零模型）
   ├─ runner.py        多视角 × 多模型交叉验证 + 锚点复核 + 台账
   ├─ report.py        专业审计报告生成（不调模型，可单独重算）
   ├─ stale.py         巡检：指纹变 → STALE
   ├─ acceptance.py    自验收（离线用例）
   ├─ contract.py      输出契约 + 锚点定位 + 交叉验证计票 + 反刷绿门
   ├─ providers.py     模型调用层（读 opencode.json 的 provider）
   ├─ perspectives.json 视角×模型配置
   └─ rubric/*.md      六个视角审查清单
```

## 用法

```bash
# 1) 拆页
python audit/pages.py --pdf "xxx.pdf" --out audit/state/manuscript

# 2) 识图（可选，图页多时建议；默认从 perspectives.json 读 vision 模型）
python audit/vision.py --manuscript audit/state/manuscript/manifest.json --pages 25-32

# 3) 规则检查
python audit/rules_check.py --manuscript audit/state/manuscript/manifest.json \
  --out audit/state/rules.json

# 4) 多视角 × 多模型主审 + 复核 + 台账 + 自动生成报告
#    （跑单个视角加 --perspectives 03_security；省额度用）
python audit/runner.py --manuscript audit/state/manuscript/manifest.json \
  --config audit/perspectives.json

# 5) 从已有 state 重新生成专业审计报告（不调模型）
python audit/report.py --manuscript audit/state/manuscript/manifest.json \
  --state audit/state --config audit/perspectives.json

# 6) 巡检
python audit/stale.py --manuscript audit/state/manuscript/manifest.json

# 自验收
python audit/acceptance.py
```

## 模型（perspectives.json，可替换）

全部为省额度档（无 pro），且经 `coding/v3` 实测可用：

- 主审（每视角 3 个，同一份材料同一 rubric 交叉验证）：
  `deepseek-v4-1-flash-261214`、`glm-5-3-flash-260828`、`doubao-seed-2-1-lite-260915`
- 独立复核：`deepseek-v4-1-flash-economy-261214`（∉ 主审模型）
- 识图：`doubao-seed-2-1-lite-260915`

> `coding/v3` 编码套餐只支持部分模型，其余会返回 `404 UnsupportedModel`；
> 5 小时额度用尽会返回 `429 AccountQuotaExceeded`，此时 runner 判 `child_failed` / `no_artifacts`（fail-closed，不假绿）。
> 省额度：`--perspectives 03_security` 单视角跑，或把 `authors` 减到 2 个。

凭据从 `~/.config/opencode/opencode.json` 的 `coding-plan` provider 读取，不硬编码、不进台账。

## 注意

- `audit/state/` 被 gitignore，不入库。
- 依赖 `pymupdf`（拆页/渲染）：`pip install pymupdf`。
