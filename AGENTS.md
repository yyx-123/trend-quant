# AGENTS.md（ZCode / 通用 agent 的仓库入口）

本仓库的**权威仓库指引是 `CLAUDE.md`**（项目概览、常用命令、架构分层、硬约束、时区约定、测试约定）。
本文件只做指针、不复制内容——避免两处漂移；如两者冲突，以 `CLAUDE.md` 为准。

- **首次进入本仓库**：先读 `CLAUDE.md`。
- **要做投研（发课题 / 提实验 / 看历史结论）或要看看板**：读技能
  `.agents/skills/trend-quant-research/SKILL.md`——开工三件事、投研工作流七步、
  五个评估模块的 spec 形状与成本预算、判定口径的误读清单、MCP/CLI/文件三条通道、
  看板与 JSON 接口、生产健康度自查、血泪清单。
  历史研究结论在台账 DB（`scripts/research_cli.py --db data/trend_quant.db topics|ledger`）
  与 `research/topics/`、`docs/`。
- **生产库** `data/trend_quant.db`：读取用只读连接（`file:...?mode=ro`）；写入必须走服务面
  （`engine_*`/`research_*` 上有 append-only 触发器，`UPDATE`/`DELETE` 会 ABORT）。
