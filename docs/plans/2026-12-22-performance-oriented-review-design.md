# 绩效导向独立评审与双向归因设计

> 日期：2026-12-22  
> 状态：需求已确认，进入实施计划  
> 范围：新版三档绩效、分维度证据、双向归因、优化导向 ReviewAssessment、宽基与风格 ETF 代理市场背景。

## 1. 问题与目标

现有 ReviewAssessment 能检查覆盖、替代解释、结论边界和计划动作，但没有强制评审者回答“下一步怎样让策略达到合格线或优秀线”。本设计在不削弱统计判定、证据审计和只读权限的前提下，为评审增加第二条主轴：绩效诊断与优化指导。

目标不是自动生产策略，也不是让市场指数直接决定选股，而是让每批评审都必须形成可验证的优化闭环：**定位维度短板 → 同时识别优势来源 → 区分事实与假设 → 选择归因或优化实验 → 写明成功、证伪与保护条件。**

## 2. 已确认的绩效口径

三个维度为收益（年化收益）、回撤（最大回撤与最长水下交易日，二者 AND）和性价比（Sharpe）。所有指标使用同窗、既定成本、100 万元初始资金的费后组合证据；每日实际持仓最多 25 只。

- 潜力维度：年化 ≥10%；MDD ≥-25% 且最长水下 ≤189 交易日；Sharpe ≥0.8。
- 合格维度：年化 ≥15%；MDD ≥-20% 且最长水下 ≤126 交易日；Sharpe ≥1.0。
- 优秀维度：年化 ≥20%；MDD ≥-15% 且最长水下 ≤63 交易日；Sharpe ≥1.5。
- 合格策略：三个维度全部合格。
- 潜力策略：未全部合格，至少两个维度合格，其余未合格维度至少达到潜力线。
- 优秀策略：先全部合格，再至少两个维度达到优秀线。
- 缺必需指标或实际持仓序列时为 `unknown`，不得当作未达标或用 `None` 绕过；事件、分桶、分布为 `not_applicable`。

绝对绩效与相对 `confirmed/rejected/inconclusive` 继续完全分离。

## 3. 分维度证据与版本兼容

新增唯一 `assess_performance` 纯函数，返回版本化的 `performance_dimensions`、总体等级、三维目标状态、实际持仓门和缺失字段；评审与关题不得复制三档规则。最长水下交易日复用 `portfolio.reports.drawdown_durations` 的 `max_underwater_days`，不使用 `max_dd_recovery_days` 替代。现有已修复路径少计一天的问题集中修正为“历史高点到下一次新高的交易日差”，期末未修复按已持续交易日计，并更新对应测试。

新证据使用 `research_performance.v2`。历史记录不改写：旧等级不能直接冒充新版；只有完整的新口径输入可以重算，否则显示 `unknown` 和缺失原因。walk-forward 不用资本重置后的拼接路径虚构单策略等级，保留逐折与不可用边界。

## 4. 双向归因与优化导向 ReviewAssessment

新写入评审使用 `review_assessment.v2`，旧评审只读兼容。原六字段和操作性 `next_action` 保留，新增两个对象。

### 4.1 `performance_diagnosis`

- 目标档与 focus 候选，以及为什么选择它；
- `annual_return / drawdown / sharpe` 三个维度的指标、分档、目标差距和缺失原因，直接复用 `assess_performance` 的 dimensions/gaps/targets；
- `priority_dimension`：按 annual_return > drawdown > sharpe 选择最优先未达到当前目标的维度，不跨单位比较百分比差距；目标已达成为 null，扫描中先遇 unknown 也为 null，不能越过缺失证据选择后续维度；
- 归因发现：每条包含维度、`strength|weakness`、陈述、`observed|hypothesis` 和证据 locator；
- 优势发现用于生成保护条件，避免控回撤时砍掉收益来源。

描述性相关只能记为 `observed` 事实，因果解释没有对照证据时必须保留为 `hypothesis`。

### 4.2 `optimization_guidance`

- `kind`：`attribution | optimization | validation | stop`；
- 作用机制与选择理由；
- `expected_information`：本批至少能区分哪些原因，或验证哪个可测优化；
- `success_criteria` 与 `falsification_criteria`；
- `guardrails`：已达目标的优势维度和执行约束不得被无意牺牲；
- `market_context_implications`：每项只允许 hypothesis + 证据 locator，并显式 `direct_universe_change=false`；禁止携带 universe/spec/diff/pool_changes。

非停止建议必须给出非空预期信息、成功/证伪条件和保护条件；optimization 必须针对 priority_dimension，未达优秀线时拒绝无关泛化 validation。`observed` 必须有真实 section + JSON Pointer，focus 指标须与 canonical 证据对账；stop 可豁免后续实验清单，但仍需非空理由和停止规则证据。信息增益不足、只是换参数碰运气的建议不应通过评审。归因是优化路径的一种实验形态，不再被手册笼统禁止；与绩效短板无关的泛化验证仍不得抢占未达优秀线前的主要预算。

## 5. 同期市场背景

新增版本化 `market_context`，默认使用固定 ETF 代理面板：沪深300ETF（510300.SS）、中证500ETF（510500.SS）、创业板ETF（159915.SZ）、红利ETF（510880.SS）。面板覆盖宽基、成长和红利风格，名称明确写为 ETF 代理，不冒充真实指数或指数全收益。使用独立的 `REPORT_CONTEXT_BENCHMARKS` 描述表，不扩充会驱动日更兜底池和标的管理的 `INDEX_BENCHMARKS`。

每个代理使用与实验相同窗口，展示年化收益、最大回撤、最长水下交易日、Sharpe、数据版本与覆盖状态。缺数据显式 `unavailable + warning`，不得静默删除。ETF 代理使用 qfq 收盘序列；与策略费后指标的可比性限制必须随报告披露。

`market_context` 不参与绩效分级、Verdict、holdout 或自动改池。未来有真实指数数据时，以新的数据源和 `proxy_type=index` 替换面板，不改变评审 schema。

## 6. 报告与渐进披露

新实验的 `report.market_context` 保存完整市场背景；默认评审输入携带紧凑面板，历史实验仍按摘要投影，不用当前行情给旧报告静默回填。实验页通过独立结构化表格展示，双报告 HTML/MD 同源增加同期市场基准表，并将策略三维状态、优势来源、短板假设和下一批保护条件放在性能讨论之前，原始配置仍留技术附录。

## 7. 错误处理与测试边界

- 缺最长水下、持仓或行情：显式 `unknown/unavailable`，不得默认为 0。
- 旧评审、旧实验只读保留，不回写、不重跑、不触碰真实研究预算。
- 所有新逻辑用纯函数、合成净值和临时 SQLite 测试；覆盖三档边界、三维 AND、优秀三选二、双向归因校验、停止建议例外、市场数据缺失和未来指数源替换。
- 定向测试后运行研究相关回归与全量 pytest；最终复核 diff，确保没有生产库写入、正式实验或并行执行配置变化。
