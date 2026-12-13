# 投研层探索控制层：实现说明与操作指南

> 日期：2026-12-06
> 状态：已实现；独立代码审查 PASS；全量测试 1876 passed。
> 范围：Research Charter、Batch Protocol、Coverage、ReviewAssessment、local/bounded 关题。
> 不在本次范围：修改回测引擎、目标化 verdict、DSR/FDR 改阈值、自动 holdout、生产自动上线。

## 1. 设计

现有 Experiment/Run/Verdict 仍是唯一确定性执行核心。新增层只负责：

- Research Charter：研究范围、主目标、探索轴、预算和停止规则；
- Batch Protocol：当前一批具体计划格；
- Coverage：由 DB 重建实际覆盖，不依赖 Agent 自报；
- ReviewAssessment：独立子 Agent 的只读审查回执；
- local/bounded 关题：限制结论不能超过实际证据范围。

看到结果后可以形成新批次，不得修改旧批次的 spec 或 verdict。

## 2. 新增表

- research_charters
- research_batch_protocols
- research_protocol_cells
- research_experiment_protocol_links
- research_reviews

全部 append-only。历史表不改写，旧课题没有 charter 时走原流程。

## 3. 主要规则

### 计划格链接

- cell 的 topic、evaluation_module 和规范化 planned_spec 必须与 Experiment 完全一致；
- Experiment 与链接在同一事务中写入；
- charter.budget.max_experiments 是该 charter 的非复现、非 rejected_intake 实验上限；
- rejected_intake 不消耗预算，也不产生有效链接；
- rerun 继承原 cell，但不增加预算或新覆盖；复现资格只信实验行的不可变标记，调用方不能声明；
- 有 Charter 的课题，新实验必须绑定 cell；未解释的 unplanned 非复现实验会阻断 bounded；
- 新 Charter 版本必须 supersede 最新版本，AI 不能修改预算；预算按课题跨版本累计；
- bounded 只计算当前有效 Charter/Protocol lineage，superseded 格仅用于审计；关题 scope 不得超过最新 Charter。

### 覆盖口径

- rejected/inconclusive：execution_coverage=completed；
- inconclusive：证据不足，不等于无效；
- failed/rejected_intake：不算有效覆盖；
- reproduction：保留审计足迹，不增加新覆盖；
- bounded：每个 required cell 必须有非复现 verdicted 实验或显式 skip_reason。

### 审查

主 Agent 调用 review-input 生成 ResultPack，再把该包交给新的独立审查子 Agent。子 Agent 不运行实验、不修改 verdict、不发 holdout、不晋升策略。主 Agent 只校验并保存其 JSON，不改写审查内容。

## 4. CLI 示例

以下仅为接口示例，测试时使用 --db 指向临时库，不要用缺省生产库。

### 创建 Charter

```bash
.venv/Scripts/python.exe scripts/research_cli.py --db <TMP_DB> --new-ai-session research-explore   create-charter --topic T001 --claim-scope bounded   --objective '{"primary":"mdd_reduction","constraints":{"annual_return_cost_pp":2}}'   --axes '{"universe":["csi300","chinext"],"regime":["common","local"]}'   --budget '{"max_experiments":12}'   --stop-rules '{"on_exhausted":"stop_scoped"}'
```

### 创建本批 Protocol

```bash
.venv/Scripts/python.exe scripts/research_cli.py --db <TMP_DB> --session <AI_SESSION>   create-protocol --charter <CHARTER_ID> --cells '[
    {
      "family_key":"position_stop",
      "role":"anchor",
      "evaluation_module":"portfolio_backtest@1",
      "hypothesis":"沪深300慢退出语境下止损可能降低回撤",
      "dimensions":{"universe":"csi300","signal_exit":"slow_macd"},
      "planned_spec":{"base":"base-v1@1","diff":[],"window":["2022-01-01","2023-12-31"]},
      "required":true,
      "expected_information":"识别锚点结果是否只在大盘宽基成立"
    }
  ]'
```

实际实验的 spec 必须与 planned_spec 完全一致；上面 diff 仅演示结构，不构成合法回测配置。

### 绑定实验与读取覆盖

```bash
.venv/Scripts/python.exe scripts/research_cli.py --db <TMP_DB> --session <AI_SESSION>   propose-experiment --topic T001 --eval portfolio_backtest@1   --protocol-cell <CELL_ID> --spec '<与 planned_spec 完全一致的 JSON>'   --hypothesis '与计划格一致的假设'

.venv/Scripts/python.exe scripts/research_cli.py --db <TMP_DB>   coverage --topic T001
```

### 生成审查输入并保存审查

```bash
.venv/Scripts/python.exe scripts/research_cli.py --db <TMP_DB>   review-input --topic T001 --protocol <PROTOCOL_ID>

.venv/Scripts/python.exe scripts/research_cli.py --db <TMP_DB> --new-ai-session independent-reviewer   record-review --topic T001 --protocol <PROTOCOL_ID>   --experiments E0001   --reviewer-model '<MODEL_VERSION>' --skill-git-hash '<SKILL_HASH>'   --assessment '{
    "covered_cell_ids":["<CELL_ID>"],
    "missing_critical_cell_ids":[],
    "alternative_explanations":["结果也可能来自市场状态变化"],
    "next_action":{"kind":"stop_scoped"},
    "claim_limit":"仅限当前锚点语境，其他资产未检验",
    "holdout_requested":false
  }'
```

### 关题

```bash
.venv/Scripts/python.exe scripts/research_cli.py --db <TMP_DB> --session <AI_SESSION>   conclude T001 --conclusion '仅在当前锚点语境有证据，其他资产未覆盖'   --claim-scope bounded
```

计划课题必须显式传 local 或 bounded。旧课题可继续省略 claim_scope。

## 5. 看板与物化

- /research-ledger/topics/<TOPIC_ID>/coverage
- /research-ledger/topics/<TOPIC_ID>/coverage.json

有计划课题物化新增：

- PLAN.md
- COVERAGE.md
- REVIEW.md

这些文件均由 DB 重建，不应手工维护。

## 6. 测试

- tests/unit/test_research_plans.py
- tests/unit/test_research_coverage.py
- tests/integration/test_research_coverage.py
- tests/unit/test_research_review.py
- tests/unit/test_research_cli_exploration.py
- tests/integration/test_research_exploration.py
- tests/unit/test_research_stage0.py
- tests/api/test_research_ledger_api.py

端到端用例覆盖：charter/protocol 冻结、实验链接、verdict、覆盖、独立审查、bounded 关题、物化和 rerun 继承。
