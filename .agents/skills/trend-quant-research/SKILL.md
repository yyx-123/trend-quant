---
name: trend-quant-research
description: 在本仓库（trend quant：投研层 + 标的看板）里做量化投研与查看看板时的操作手册。当用户提到"发起/继续投研课题、提实验、跑回测、看历史研究结论或台账、看看板/标的看板/行情页/批量回测、查数据或调度是否正常"时使用。覆盖：开工前的三件事、投研工作流七步、Research Charter / Batch Protocol 探索控制层、Coverage 覆盖矩阵、独立 ReviewAssessment、local/bounded 关题、五个评估模块的 spec 形状与成本预算、判定与统计口径的常见误读、候选结论的横向/纵向/质疑挑战扩展检验、Agent 标准 CLI、文件与 Web 人类看板、Web 看板与 JSON 接口、数据与服务健康度自查、以及读数字时的口径边界。
---

# 投研层操作手册（本仓库）

> 用途：在本仓库内做投研（发课题 → 提实验 → 跑 → 判定 → 关题），或用台账/看板查历史。
> 两条原则：**一切结论以台账 DB 为唯一真源**；**先读台账再提假设**（工具文档本身就写着这条）。
> 本文的命令与路径均为本机可直接执行的形式。

## 0. 开工前必做三件事（不要跳）

```bash
# 0.1 读台账：已有/历史课题、实验、判定（含失败实验与复现）
.venv/Scripts/python.exe scripts/research_cli.py topics
.venv/Scripts/python.exe scripts/research_cli.py ledger
# 历史课题另读 data/research/legacy_research_topics.json；禁止连接 Production SQLite

# 0.2 读最近一个已关课题的结论与教训（避免重复劳动、避免重复踩坑）
#     从上一步拿到 topic_id 后，读旧归档 research/topics/ 或新目录 data/research/topics/ 中对应课题的：
#       TOPIC.md        结论 + 实验清单 + 关题时冻结的平台量化摘要
#       RESEARCH_LOG.md 逐实验过程、教训与问题登记（阻塞问题/非阻塞问题）
#     注意：research/topics/ 被 .gitignore 忽略 → 结论的权威副本必须另存 docs/（见 §10）

# 0.3 自查数据与调度（§7）——数据不新鲜时，任何"最新"结论都是错的
```

同 spec 会被 exact 重复检测硬拒（确实要重提用 `--allow-duplicate`）；**已失败**的实验走 `rerun`（复现不计新尝试）。

## 1. 投研工作流七步

| 步 | 动作 | 标准 CLI | 关键约束 |
|---|---|---|---|
| 1 | 提课题 | `propose-topic --title --question` | 新框架首个课题为 T101；问题要可判定 |
| 2 | 提实验 | `propose-experiment --topic --eval --spec --hypothesis [--run]` | `spec` 是 JSON 字符串；不加 `--run` 会停在 queued，需 `run <exp_id>` 派发 |
| 3 | 跑 | `run <exp_id>` | 只接受 queued；重复派发会烧试次 |
| 4 | 平台给建议 | `status <exp_id>` / `get-experiment <exp_id>` | suggested ∈ confirmed / rejected / inconclusive |
| 5 | 确认判定 | `confirm <exp_id> --verdict --reasoning` | **只能按建议或降格**；reasoning 必填 |
| 6 | 关题 | `conclude <topic_id> --conclusion --grade` | 计划课题另传 `--claim-scope local|bounded` |
| 7 | 晋升入库 | `promote <exp_id> --strategy-id` | 只有 `confirmed` 可晋升为本地候选 |

三种实验形态：
- **创建型**：`base=blank-base@1`，七槽全填。免 compound，对照自动切买入持有；**判定不是 confirmed 就不会入库**，也就没有可继续改进的策略线。
- **改进型**：`base=<库内版本>`，`diff` 只改一个槽（决定血缘与判定口径）。
- **复现**：`rerun <exp_id>`，同 spec 同 `attempt_index`、`is_reproduction=1`、不计尝试计数；已关课题也可复现。

会话归属：CLI 加 `--new-ai-session <LABEL>`（新 AI 会话）或 `--session <id>`；**不要用缺省的 human-default**（治理动作按 human/AI 归属记账，冒名会污染审计）。Agent 会话只通过标准 CLI 参数归属。


### 1.5 探索控制层：Research Charter → Batch Protocol → ReviewAssessment

需要多批次探索的课题，在七步执行核心外使用轻量批次循环。**人类通过自然语言发起课题；Agent 负责创建计划、绑定实验和调用标准 CLI，CLI 不是人类操作入口。结果可以启发下一批新假设，但不得回头改变旧实验的评价口径。**

1. **Research Charter**：写清研究问题、候选探索轴、主目标与约束、总预算和停止边界；冻结后不可修改。
2. **Batch Protocol**：每批只冻结 2–4 个具体 cell。cell 的 spec 必须与后续实验完全一致；不要求课题开始时预写所有后续方向。**有 Charter 的课题，新实验必须绑定 cell；无格非复现实验会阻断 bounded。新 Charter 版本必须 supersede 最新版本，AI 不能自行提高预算。**
3. **Coverage**：每批结束后读取 `coverage --topic <id>`，区分执行覆盖、证据判定和结论边界。全池混合不等于完成资产分层。
4. **ReviewAssessment**：主 Agent 用 `review-input` 生成只读结果包，再创建**独立审查子 Agent**。子 Agent 只读结果包，不运行实验、不改 verdict、不发 holdout、不晋升策略；返回固定 JSON 后由主 Agent 通过 `record-review` 追加保存。
5. **下一批或停止**：看到结果后可提出新方向，但先形成新 Batch Protocol 再运行；计划外新假设形成新 Charter 版本。失败工程走 rerun，局部证伪不等于普遍无效，不显著不等于无效果。
6. **关题**：有计划课题必须传 `--claim-scope local|bounded`，且不得超过最新 Charter 的范围。local 允许单格有界收尾；bounded 只检查当前有效 lineage 的 required cell，要求非复现 verdicted 实验或明确 skip_reason；superseded 格仅用于审计，一期不自动关成 general。

目标 CLI（详见 `scripts/research_cli.py --help`）：`create-charter`、`create-protocol`、`coverage`、`review-input`、`record-review`。提实验时加 `--protocol-cell <CELL_ID>`；复现保留原格归属，但不消耗新探索预算。

## 2. Agent 操作通道与数据边界

| 通道 | 入口 | 说明 |
|---|---|---|
| 标准 CLI | `scripts/research_cli.py`：`topics` `modules` `propose-topic` `create-charter` `create-protocol` `propose-experiment` `get-experiment` `status` `ledger` `coverage` `review-input` `record-review` `confirm` `rerun` `run` `recompute` `promote` `propose-module` `conclude` | AI 必须加 `--session` / `--new-ai-session`；研究 MCP 已删除 |
| 人类 Web | `python -m research_app`，默认 `127.0.0.1:8001` | 查看台账、确认判定、关题与人工 holdout；不是 Agent 执行通道 |
| 文件 | `data/research/topics/<topic_id>_<标题>/`（TOPIC.md、PLAN.md、COVERAGE.md、REVIEW.md、实验报告与 manifest） | 运行产物被 gitignore；权威副本另存 `docs/`；旧 `research/topics/` 只读归档 |

默认研究库为 `data/research/trend_quant_research.db`，行情输入为 `data/trend_quant.db` 的只读连接。可用 `TREND_QUANT_RESEARCH_DB_PATH`、`TREND_QUANT_RESEARCH_MARKET_DB_PATH` 和 `TREND_QUANT_RESEARCH_TOPICS_DIR` 覆盖；精确复现使用不可变快照。CLI 在任何建库前拒绝 Production SQLite，不能再用 `--db data/trend_quant.db`。

## 3. 实验 spec 形状（5 个评估模块）

| `evaluation_module` | spec 必需字段 | 备注 |
|---|---|---|
| `portfolio_backtest@1` | `base`（`blank-base@1` 或库内版本）、`diff`（创建型填七槽；改进型一条槽改动）、`window`；可选 `window_mode: "walk_forward"` + `n_folds` | 改进型 diff 形如 `{"slot":"sizing","from":"equal_risk@1","to":"equal_risk@1","params":{...}}` |
| `event_study@1` | `event: {module, params}`、`universe`（如 `liquidity_default` 或显式符号列表）、`horizons`、`primary_horizon`、`expect: positive/negative`、`event_side`（`entry`/`exit`/`both`）、`window` | 秒级；事件前瞻收益 vs 无条件分布 |
| `bucket_analysis@1` | `signal_module`、`feature`（`atr_pct`/`momentum_20`/`er_10`）、`buckets`、`horizons`、`universe`；可选 `expect` | 秒级~几十秒（池子相关）；置换次数由模块常量决定并落库在 `baseline.n_permutations` |
| `distribution@1` | `metric`（`atr_pct`/`momentum_20`/`er_10`）、`universe` | 描述性，不出判定 |
| `head_to_head@1` | `base`、`ref`（两条策略版本引用） | 两条腿直接对拍，判定门与 backtest 同 |

**七槽**（`diff` 的 `slot`）：`universe` / `signal` / `rank` / `sizing` / `portfolio_risk` / `position_risk` / `execution`。
枚举实际可用模块与库内版本（**以命令输出为准，不要背清单**）：

```bash
.venv/Scripts/python.exe scripts/research_cli.py modules
.venv/Scripts/python.exe scripts/research_cli.py library
```

命名的约定：`blank-base@1` 是创建型空底；库里另有若干可直接做 base 的策略版本与 `bench-*` 对照基准。

## 4. 成本预算（决定怎么设计实验）

| 场景 | 量级 |
|---|---|
| ETF 池（两百余只）× 10 年 × 1 腿 | 数秒 |
| 全池（近九百只）× 10 年 × 1 腿 | **约 2 分钟** |
| 改进型 diff **带数值参数** | 腿数 ×3（平台自动补 2 个高原探针：选定值邻域） |
| walk_forward N 折 | N 折 × 2 腿（另出拼接与折间诊断） |

**做法**：先用 ETF 池或短窗口冒烟确认"能跑完且口径对"，再上全池全样本；模块互换类 diff **不带数值参数**可免探针成本。

## 5. 判定与统计口径（不要误读）

`confirmed` 的实质条件（`src/research/verdict_rules.py`）：
ΔSharpe > `min_delta_sharpe`（仅初筛）+ **配对 t ≥ max(1.645, t₀.₉₅(n−1))** + **DSR_on_diff > `min_dsr_on_diff`** + plateau 非孤峰 + regime 无塌陷（任一段 ΔSharpe ≤ −0.3）。

四条必知：

1. **DSR 门是否真的生效取决于配置**：`min_dsr_on_diff` 缺省为 0 ⇒ 该门恒真、平台**没有多重检验折扣**；evidence 里的 `dsr_gate_binding` 就是如实标注。此时唯一实质门槛是一次**未校正**的单尾 5% 配对 t 检验（+regime+plateau）。
2. **plateau**：`peak`（真孤峰）否决；`unknown`（邻域点 <2，证据不足）**也否决**；`None`（模块互换类 diff，无参数可扰动）放行但留 `plateau_evidence_absent` 告警。引用 confirmed 时一并带 plateau 状态。
3. **配对显著性作用在"差序列"**：十年日频下 ΔSharpe≈0.2 → t≈0.63，**检不出来**；差序列口径的检出下限约 0.5。所以"方向对但 t 不够 → inconclusive"是常态，不是异常。
4. **事件类证据偏乐观**：事件按日成簇 + 前瞻窗口大量重叠时，名义 5% 的检验实际拒绝率明显高于名义（模块另有"最小事件日门"兜底）→ **不要把 event 的 confirmed 当强证据**。

另：课题 FDR 只对"能算出 p 的实验"做、只作建议；平台**不做跨实验 p 值合并**（独立性不成立）。

### 5.5 候选结论的三维扩展检验（关题/推荐前必答）

发现候选规律后，不得只在原标的、原窗口、原条件组合里收尾。关题、推荐或写"可用于……"前，依次回答下面三问；某维未做时，结论必须写成"仅在 X 类别、Y 窗口与 Z 条件下有证据，其他范围未覆盖"，**未测试不等于证伪，已证伪也不等于对所有标的/周期无效**。

#### 1. 横向扩展：能否扩展到其他类别标的？

- 按结论的外推主张选择相邻类别做同规则对照（如宽基 ETF / 行业 ETF / 策略 ETF / 个股），不要用原类别的显著性代替其他类别。
- **先查指标分布，再搬规则**：比较中位数、p95/p99、阈值以上时间占比；同一固定阈值在不同类别可能分别是日常状态与极端状态。必要时另测自身滚动分位，但须注明这是新规则而非原规则复现。
- 检查波动、流动性、涨跌停/停牌、幸存者偏差和收益右尾；同时看均值、中位数与胜率，防止少数极端反弹制造"平均有效"。
- 样本太少就写"证据不足"，不要为了得到方向一致而减少类别或隐去反例。

#### 2. 纵向扩展：能否推演到其他历史周期？

- 除探索段/验证段外，按逐年或明确 regime 拆分，识别效应是否集中于少数年份、事件日或单次市场反弹；大窗口显著不代表其中各段都有效。
- **同时列事件收益、同池基线与超额**：正收益不等于 alpha。共同反弹年基线可能同样很高；下跌/震荡年才可能体现相对修复。
- 注意上市覆盖、事件日聚集和幸存者偏差随时间变化，不能把样本结构变化全部解释成市场规律。
- 未覆盖的时段不作判断："2024 年后未检验"不能说成"以后无效/有效"。holdout 仍按 §8.7 授权，不得自行触碰。

#### 3. 质疑和挑战：有条件/没有条件，结论怎样变化？

- 做条件分解与反事实对照：只有 A、只有 B、A+B、无 A/B（或匹配基线）。例如"只有涨幅 / 只有 UI / 涨幅+UI / 同日同为高涨幅但无 UI"，区分条件本身与组合条件的增量。
- 做简单替代与匹配对照：用当前回撤、波动率、动量等简单变量替代候选指标；与同日同状态其他标的比较，排除"涨多必跌""跌多必反弹"和市场共同 beta。
- 主动寻找反例与非线性：中度状态与极端状态可能方向不同；阈值邻域、持有期和资产类别都要看，不能把局部规律线性外推。
- 同时报效应量、均值/中位数/胜率、事件数与独立事件日数，警惕均值-中位数背离和右尾驱动。**事件显著不等于组合赚钱**：继续检查费用、换手、现金敞口、退出后再入场与实际成交。

留痕要求：`RESEARCH_LOG.md` 与关题/推荐报告必须有"横向扩展 / 纵向扩展 / 质疑挑战"三项，分别写已做对照与结果，或未覆盖原因；不能用一句"可能可以推广"跳过。

## 6. 看板与页面（Web，默认 `http://127.0.0.1:8000`）

| 页面 | 路由 | 作用 |
|---|---|---|
| 标的看板 | `/subject-market` | 按 L1/L2/L3 分类的趋势看板（前端接口 `/subject-market/api/dashboard`） |
| 标的查看 | `/market-view` | 单标的日/周/月 K + 指标 + 自选/持仓（`/api/symbols`、`/api/daily?symbol=`、`/api/my-trades?symbol=`） |
| 批量回测 | `/batch-backtest` | 全池 × 多策略批量回测与批次对比（`/api/run`、`/api/runs`、`/api/runs/<id>/snapshot`） |
| 策略管理 | `/rule-backtest` | 规则策略编辑与单标的回测（`/api/meta`、`/api/run`、`/api/result/<id>`、`/api/progress/<id>`） |
| 投研台账（独立应用 8001） | `/research-ledger` | 课题/实验/判定 + 报告 JSON + 确认判定 / 关题 / 人工 holdout |
| 标的管理 | `/instruments` | 标的池、分类、ETF 成分 |
| 手工交易 | `/manual-trade` | 人工交易记录 |

**鉴权**：所有页面与 `/api` 都要登录（AuthWall 对页面 303 跳 `/login`、对 `/api` 返 401；豁免仅 `/login`、`/api/auth/login`、`/static`、`/favicon.ico`、`/mcp`）。因此：

- 有浏览器：用 `browser-use` / `web-gui-tester` 技能打开页面（口令让用户提供或由用户自己操作）。
- **无口令时读数据的替代路径**：MCP 工具（`dashboard` = 标的看板的服务端实现、`symbol_detail`、`open_positions`）；或只读连接直读库；或读 `exports/`、`logs/app/app.log`。

### 6.1 「以往的看板」怎么查（快照表不存历史）

`dashboard_snapshot` 是**单行覆盖写**（`id=1` UPSERT）→ 只有最新一份快照，没有历史。要看历史状态，读这些表：

| 想看什么 | 读哪里 |
|---|---|
| 某标的在历史某日的价格/趋势/指标 | `market_data_qfq(symbol, time)`、`trend_daily`、`indicator_daily`、`trend_rolling_daily`（后两者带 `data_version`，可判断缓存是否陈旧） |
| 过去某次回测的净值/成交/未成交 | `engine_runs`（血缘：`config_hash` / `data_version` / `git_hash`）→ `engine_daily_nav` / `engine_fills` / `engine_unfilled` / `engine_positions`（**join 必须带 `run_id`**，见 §8 第 2 条） |
| 过去某批批量回测的结果与对比 | `batch_backtest_runs` → `batch_backtest_cells`（逐标的逐策略指标）+ `batch_backtest_symbol_features` |
| 历史手工交易与盈亏 | `manual_trades` |
| 历史投研结论 | 新 Research DB + legacy manifest + 新旧课题文件 + `docs/` |

```bash
# 例：某标的最近 5 个有数据的交易日（只读）
PYTHONPATH=src .venv/Scripts/python.exe -c "
import sqlite3; c=sqlite3.connect('file:data/trend_quant.db?mode=ro',uri=True); c.row_factory=sqlite3.Row
for r in c.execute(\"select time,close from market_data_qfq where symbol='<SYMBOL>' order by time desc limit 5\"): print(dict(r))
"
```

## 7. 健康度自查（先查再信任何"最新"数字）

```bash
# 服务在不在（200/303 = 活；401 = 活的但未登录）
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/login
# 进程启动时间 = 当前在跑的代码版本（uvicorn 起于何时）
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Select ProcessId,CreationDate,CommandLine | Format-List"
```

```bash
# 数据新鲜度 / 调度 / 孤儿 / 快照（只读）
PYTHONPATH=src .venv/Scripts/python.exe -c "
import sqlite3; c=sqlite3.connect('file:data/trend_quant.db?mode=ro',uri=True); c.row_factory=sqlite3.Row
for t in ('market_data_raw','market_data_qfq'):
    print(t, c.execute(f'select max(time) m from {t}').fetchone()['m'])
print('jobs', [dict(r) for r in c.execute('select job_type,run_date,status,created_at from job_runs order by rowid desc limit 5')])
print('running runs', c.execute(\"select count(*) from engine_runs where status='running'\").fetchone()[0])
r=c.execute('select kind,computed_at from dashboard_snapshot order by rowid desc limit 1').fetchone(); print('snapshot', dict(r) if r else None)
"
```

**怎么读这些信号**：

- **进程启动时间决定"当前跑的是哪份代码"**：重启之前，任何已提交的修复都**不生效**；重启时 startup sweep 会把死亡进程留下的 `running` 孤儿实验/run 收割为 failed。
- **`max(time)` 应等于最近一个交易日的日期**（周末/节假日不算缺）。缺日 → 查 `job_runs` 与 `logs/app/app.log`：常见形态是行情供应商请求超时 → 逐标的 2 次重试（单标的数分钟），一轮全池可能耗时数小时；**这类故障靠供应商侧/配额排查，不靠重启服务**。
- **看板快照的 `computed_at`** 应接近当前时间（盘中口径）；过旧说明刷新链路停了。
- **`running` 孤儿 > 0** 说明有进程死亡残留（不会自己消失，等下次启动收割）。
- 数据不新鲜时：报告里不要出现"最新""当前市场"这类措辞，也不要把旧数据当今日行情。

## 8. 血泪清单（读数字 / 写查询前先看）

1. **`engine_fills.fill_price` 含滑点**，不是当日收盘价 → 拿它算涨跌幅会得出假的"贴板成交"。
2. **join 引擎子表必须带 `run_id`**：`order_id` 只在 run 内唯一（每个 run 都从 `O-00001` 起编）→ 忘带约束会静默放大行数并张冠李戴。
3. `mc_bands.max_drawdown` 是**加性 cumsum** 路径上的回撤，可以小于 −100%，不是回撤；`final_equity.low` 可为负。别把它读作"回撤置信带"。
4. walk_forward 的"拼接"指标不是任何单条策略路径的指标（各折独立重启资金）→ Δ回撤尤其别直接读。
5. 研究期间**不要在同一工作区改代码**：run 血缘里出现 `-dirty+N` 就说明口径不在任何提交里；并行开发会让"同一实验的两条腿"落在不同代码版本上，配对对比随之污染。
6. 生产库是 **append-only**：`UPDATE`/`DELETE` 会被触发器 ABORT；写入一律走服务面。
7. 触碰样本外（holdout 窗口）**必须由人发 token**，AI 不能自授权；CLI 的 `--token` 只能传人给的。
8. 带数值参数的实验成本 ×3（高原探针）——先冒烟再上全池。
9. 复用/引用历史实验前先看 `is_reproduction`（复现非新尝试）、`attempt_index`（DSR 试验次数输入）、`error`（工程失败原因，失败也占试次）。
10. 新旧课题目录都不作为 Git 权威副本 → 交付时把结论与报告副本写进 `docs/`。

## 9. 口径边界（影响你怎么解读结果）

- **改这些口径会"重定基线"**（改后的数字不可与改前直接比较）：周/月 K 的 qfq 来源、成交价 tick 取整、过户费、ST/新股涨跌幅幅度、涨跌停板的日期维度（板块规则随日期变化）。引用历史数字前先确认它是在哪套口径下产出的。
- **涨跌幅/最小申报等交易规则是分品种、分日期的**：科创板最小申报与主板/ETF 不同；创业板幅度在注册制改革前后不同；上市初期的无限制期与 ST 的窄幅限制是否建模，取决于数据侧是否提供对应字段。
- **统计口径的三处已知边界**：DSR 门是否生效看配置（§5.1）；plateau 的 `unknown` 不放行、`None` 放行（§5.2）；事件类检验名义水平偏乐观（§5.4）。
- **要判断"某条修复/结论是否真的落地"**：读 `docs/` 下的审查与复核记录，而不是只信结论或提交信息（本仓库的审查循环会把"声称已修但未闭合"逐轮记录在案）。

## 10. 留痕与交付（AI 侧纪律）

1. 每个实验的 `hypothesis` 写成**可否证**的陈述，方向与 `spec.expect` 一致；`reasoning` 说明"结论来自哪个 evidence 字段"。
2. 过程写课题文件夹里的 `RESEARCH_LOG.md`（逐实验：配置、耗时、结果、机制验证、教训）；问题分阻塞（B）/非阻塞（N）编号登记。
3. 报告里的每个数字都要能追到台账（run_id / evidence 字段 / `report.json`），**不要手抄**；引用统计量时带上 `n_pairs`、`t_stat`、`dsr_gate_binding` 等限定语。
4. 判定只按平台建议或**降格**；不要声称"已做多重检验校正 / 已校准"（见 §5）。
5. 关题后结论冻结；后续复现只更新审计面（实验表追加行），不改结论——若与冻结摘要口径冲突，在 TOPIC.md 顶部加注记说明。
6. 结论的权威副本写进 `docs/`（新旧课题运行目录都不是 Git 权威副本）。
