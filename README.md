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

输出 `report.md`（专业版）+ `executive_summary.md`（决策者一页纸）+ `report.sha256`（内容指纹）。

**决策者一页纸**（领导先看）：一句话结论 → 风险评级 → 为什么要谨慎（最需关注的几条）→ 关键数字 →
建议拍板的三件事 → 报告怎么读。

**专业版**：封面元信息 → 决策者摘要 → 结论摘要 → 被审计对象与范围 → 审计依据与审查标准 →
审计方法论与证据链（原则 / 9 步流水线 / 可复算判定规则 / 证据三性 / 质量指标 / 偏倚控制）→
审计执行情况 → 分维度评价与风险评级 → 问题清单（P0/P1/P2，带页号/逐字锚点/票数/锚点核验/证据/校准）→
**证据充分性与风险分级校准** → **反向审计意见（红队）** → 待核项（人工复核清单）→ 整改要求与建议 →
审计局限与声明 → 附录（术语/规则检查/证据索引/本报告自审）→ 签发与复核。

**报告自身可审计**：自动生成、可原样复算、输出 `report.sha256`、每条发现可回溯到 `artifacts/` 原始产物、`acceptance.py` 契约自验收、`stale.py` 指纹巡检。

## 质量补审（quality_pass.py）—— 防止"多模型一致 ≠ 正确"

1. **证据充分性审查**：独立证据审查模型（≠ 主审 ≠ 复核）逐条判断 anchor 是否足以支撑结论：`sufficient / partial / insufficient`；
   `insufficient` → 待核；`partial` 不得单列 P0。
2. **风险分级校准**：给出 业务影响 / 发生可能性 / 现有控制 三字段（基准决策阶段见配置），由确定性规则算级别；
   **票数只作共识度、不参与定级**（规则见 report §3.3）。
3. **反向审计（红队）**：独立红队模型专门找事实错误、过度推断、反例；有异议的 P0 降为待核，交人工裁决。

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
   ├─ quality_pass.py  质量补审：证据充分性 / 风险校准 / 反向审计（红队）
   ├─ report.py        专业审计报告 + 决策者一页纸（不调模型，可单独重算）
   ├─ stale.py         巡检：指纹变 → STALE
   ├─ acceptance.py    自验收（离线用例）
   ├─ contract.py      输出契约 + 锚点定位 + 交叉验证计票 + 风险校准规则 + 反刷绿门
   ├─ providers.py     模型调用层（读 opencode.json 的 provider）
   ├─ perspectives.json 视角×模型配置
   └─ rubric/*.md      六个视角审查清单 + 07 证据充分性 + 08 红队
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

# 5) 质量补审：证据充分性审查 + 风险分级校准 + 反向审计（红队）
#    （默认两项都跑；只跑其一加 --evidence / --redteam）
python audit/quality_pass.py --manuscript audit/state/manuscript/manifest.json \
  --state audit/state --config audit/perspectives.json

# 6) 从已有 state 重新生成专业审计报告 + 决策者一页纸（不调模型）
python audit/report.py --manuscript audit/state/manuscript/manifest.json \
  --state audit/state --config audit/perspectives.json

# 7) 巡检
python audit/stale.py --manuscript audit/state/manuscript/manifest.json

# 自验收
python audit/acceptance.py
```

## 模型（perspectives.json，可替换）

全部为省额度档（无 pro），且经 `coding/v3` 实测可用：

- 主审（每视角 3 个，同一份材料同一 rubric 交叉验证）：
  `deepseek-v4-1-flash-261214`、`glm-5-3-flash-260828`、`doubao-seed-2-1-lite-260915`
- 独立复核：`deepseek-v4-1-flash-economy-261214`（∉ 主审模型）
- 证据充分性审查 / 风险校准：`glm-5-2-260617`（∉ 主审、∉ 复核）
- 反向审计（红队）：`doubao-seed-2-1-turbo-260628`
- 识图：`doubao-seed-2-1-lite-260915`

> `coding/v3` 编码套餐只支持部分模型，其余会返回 `404 UnsupportedModel`；
> 5 小时额度用尽会返回 `429 AccountQuotaExceeded`，此时 runner 判 `child_failed` / `no_artifacts`（fail-closed，不假绿）。
> 省额度：`--perspectives 03_security` 单视角跑，或把 `authors` 减到 2 个。

凭据从 `~/.config/opencode/opencode.json` 的 `coding-plan` provider 读取，不硬编码、不进台账。

## 注意

- `audit/state/` 被 gitignore，不入库。
- 依赖 `pymupdf`（拆页/渲染）：`pip install pymupdf`。
