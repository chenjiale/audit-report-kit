# audit-report-kit —— 甲方视角方案审计（多模型 · 锚点可查）

对 PDF 方案/汇报出甲方视角审计报告。借鉴 code-review-kit 的"证据链 + 反刷绿门"骨架，
把"审代码"换成"审方案"：**每条结论都锚回原文（page + 逐字摘句），锚点做确定性定位 + 复核模型双检，
页指纹变化旧结论自动 STALE。**

核心理念与 code-review-kit 一致：**不管"怎么判好坏"，只管"怎么证明你审过、结论没被编造"**。

## 与 code-review-kit 的对应

| code-review-kit | 本工程 |
|---|---|
| 文件 sha256 前后各一次 | 逐页指纹 sha256(文本层+渲染图)，绑定 PDF 真实内容 |
| 多模型主审 + 独立复审 | 6 个审计视角各一个便宜模型 + 1 个复核模型核锚点 |
| hygiene_check.py（AST/正则） | rules_check.py（关键词 0 命中 + 数字/日期抽取，零模型） |
| rubric.md 可替换 | rubric/*.md 六个视角清单 |
| 五条反刷绿门 | 同五门 + 锚点确定性定位（拦编页码/编原文） |

## 目录

```
audit-report-kit/
├─ .opencode/
│  ├─ skills/audit-report/SKILL.md
│  └─ commands/audit.md
└─ audit/
   ├─ pages.py         拆页做底稿 + 逐页指纹
   ├─ vision.py        识图：图页 → 描述稿文本
   ├─ rules_check.py   规则检查（零模型）
   ├─ runner.py        多视角主审 + 锚点复核 + 台账
   ├─ stale.py         巡检：指纹变 → STALE
   ├─ acceptance.py    自验收（离线用例）
   ├─ contract.py      输出契约 + 锚点定位 + 反刷绿门
   ├─ providers.py     模型调用层（读 opencode.json 的 provider）
   ├─ perspectives.json 视角×模型配置
   └─ rubric/*.md      六个视角审查清单
```

## 用法

```bash
# 1) 拆页
python audit/pages.py --pdf "xxx.pdf" --out audit/state/manuscript

# 2) 识图（可选，图页多时建议）
python audit/vision.py --manuscript audit/state/manuscript/manifest.json \
  --model coding-plan/doubao-seed-2-1-lite-260915

# 3) 规则检查
python audit/rules_check.py --manuscript audit/state/manuscript/manifest.json \
  --out audit/state/rules.json

# 4) 多视角主审 + 复核 + 台账（跑单个视角加 --perspectives 03_security）
python audit/runner.py --manuscript audit/state/manuscript/manifest.json \
  --config audit/perspectives.json

# 5) 巡检
python audit/stale.py --manuscript audit/state/manuscript/manifest.json

# 自验收
python audit/acceptance.py
```

## 模型（perspectives.json，可替换）

全部为省额度档（无 pro）：识图 `doubao-seed-2-1-lite`；六视角 `glm-4-5-air` / `glm-5-3-flash` /
`deepseek-v4-1-flash` / `doubao-seed-2-0-lite` / `deepseek-v4-1-flash-economy` / `qwen3-14b`；
复核 `qwen3-32b`。凭据从 `~/.config/opencode/opencode.json` 的 `coding-plan` provider 读取，
不硬编码、不进台账。

## 注意

- `audit/state/` 被 gitignore，不入库。
- 依赖 `pymupdf`（拆页/渲染）：`pip install pymupdf`。
