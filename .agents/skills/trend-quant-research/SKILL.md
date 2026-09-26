---
name: trend-quant-research
description: 在本仓库（trend quant：投研层 + 标的看板）里做量化投研与查看看板时的操作手册。当用户提到"发起/继续投研课题、提实验、跑回测、看历史研究结论或台账、看看板/标的看板/行情页/批量回测、查数据或调度是否正常"时使用。覆盖：开工前的三件事、投研工作流七步、五个评估模块的 spec 形状与成本预算、判定与统计口径的常见误读、三条操作通道（MCP 工具 / CLI / 文件）、Web 看板与 JSON 接口、生产健康度自查、以及 2026-09 已知的坑与未闭合项。
---

# 投研层操作手册（本仓库）

> 适用：在本仓库内做投研（发课题 → 提实验 → 跑 → 判定 → 关题）或用看板/台账查历史。
> 一切结论以**台账 DB** 为唯一真源；本文给出的命令与路径都在 2026-09-26 实测可用。

## 0. 开工前必做三件事（每次开始研究前，不要跳）

```bash
# 0.1 读台账：已有课题、实验、判定（含他人/历史上的失败实验）
.venv/Scripts/python.exe scripts/research_cli.py --db data/trend_quant.db topics
.venv/Scripts/python.exe scripts/research_cli.py --db data/trend_quant.db ledger

# 0.2 读最近一个已关课题的结论与教训（避免重复劳动 / 重复踩坑）
#     research/topics/T001_仓位管理初探/TOPIC.md   ← 结论 + 实验表 + 冻结量化摘要
#     research/topics/T001_仓位管理初探/RESEARCH_LOG.md ← 逐实验过程、教训 L1-L3、问题登记 B1/N1-N8
#     docs/26-09-26-首次投研任务-仓位管理/       ← 权威副本（topics/ 被 gitignore）

# 0.3 自查数据与调度（§7）——数据不新鲜时任何"最新"结论都是错的
```

**纪律**：工具文档写着"先读台账再提假设"；同 spec 会被 exact 重复检测硬拒（确实要重提用 `--allow-duplicate`，或对**失败**实验走 `rerun`）。

## 1. 投研工作流七步

| 步 | 动作 | CLI | MCP 工具 | 关键约束 |
|---|---|---|---|---|
| 1 | 提课题 | `propose-topic --title --question` | `research_propose_topic` | 课题 id 自动 `T0NN`；问题要可判定 |
| 2 | 提实验 | `propose-experiment --topic --eval --spec --hypothesis [--run]` | `research_propose_experiment` | `spec` 是 JSON 字符串；`--run` 立即同步执行，否则停在 queued 需 `run <exp_id>` |
| 3 | 跑 | `run <exp_id>` | `research_run_experiment` | 只接受 queued；重复派发会烧试次 |
| 4 | 平台给建议 | 自动 | `research_run_status` / `research_get_experiment` | suggested ∈ confirmed/rejected/inconclusive |
| 5 | 确认判定 | `confirm <exp_id> --verdict --reasoning` | `research_confirm_verdict` | **只能降不能升**（不可把 inconclusive 提成 confirmed）；reasoning 必填 |
| 6 | 关题 | `conclude <topic_id> --conclusion --grade` | `research_conclude_topic` | 关题时冻结结论 + 量化摘要；分级**可降不可升**，`supported` 还要求 0 个 rejected 且方向一致率 ≥0.7 |
| 7 | 晋升入库 | `promote <exp_id> --strategy-id` | `research_promote_to_library` | 只有 `confirmed` 实验可晋升；晋升后才有"策略线"可供后续改进型实验做 base |

补充：
- **创建型实验**（`base=blank-base@1`，七槽全填）：免 compound、对照自动切买入持有；但若判定不是 confirmed，Prompt-v1 就不入库 → 想"先创建再优化"必须先有一次 confirmed。
- **改进型实验**（`base=<库内版本>`，如 `base-v1@1`）：`diff` 只改 1 个槽（这决定血缘与判定口径）。
- **复现**（`rerun <exp_id>`）：同 spec 同 attempt_index、`is_reproduction=1`、不计尝试计数；**已关课题也可复现**（2026-09-26 裁决）。
- 会话归属：CLI 加 `--new-ai-session <LABEL>`（新 AI 会话）或 `--session <id>`；**不要用缺省的 human-default**（治理动作按 human/AI 归属记账，冒名会污染审计）。
- MCP 通道的 AI 会话由 token 自动映射，不需要也不接受传 session。

## 2. 三条通道

| 通道 | 入口 | 说明 |
|---|---|---|
| MCP | 20 个工具：13 个 `research_*`（§1 表）+ `dashboard` / `symbol_detail` / `calc_stop_loss` / `calc_stop_loss_batch` / `list_instruments` / `open_positions` / `add_trade` | 需 `TREND_MCP_TOKENS`（.env 已配）；`/mcp` 路径在 AuthWall 豁免；**不接受调用方直传 holdout token**（放行靠人绑定 + 血缘回溯）。是否挂载取决于客户端配置——没挂载时用 CLI + 直读库，能力等价 |
| CLI | `scripts/research_cli.py`，子命令：`topics` `propose-topic` `propose-experiment` `ledger` `confirm` `rerun` `run` `recompute` `promote` `conclude` | 加 `--db <path>` 指向别的库（默认生产库）；`--session` / `--new-ai-session` |
| 文件 | `research/topics/<T0NN>_<标题>/`（TOPIC.md、RESEARCH_LOG.md、experiments/EXXXX/{manifest,report,REPORT.md}、scripts/） | **该目录在 .gitignore 内**；权威副本另存 `docs/` |

## 3. 实验 spec 形状（5 个评估模块）

| `evaluation_module` | spec 必需字段 | 备注 |
|---|---|---|
| `portfolio_backtest@1` | `base`（`blank-base@1` 或库内版本）、`diff`（1 条槽改动；创建型填七槽）、`window`；可选 `window_mode: "walk_forward"` + `n_folds` | 改进型 diff 形如 `{"slot":"sizing","from":"equal_risk@1","to":"equal_risk@1","params":{"risk_budget_pct":0.005}}` |
| `event_study@1` | `event: {module, params}`、`universe`（如 `liquidity_default` 或显式列表）、`horizons`、`primary_horizon`、`expect: positive/negative`、`event_side`（`entry`/`exit`/`both`，默认 `entry`）、`window` | 秒级；事件前瞻收益 vs 无条件分布 |
| `bucket_analysis@1` | `signal_module`、`feature`（`atr_pct`/`momentum_20`/`er_10`）、`buckets`、`horizons`、`universe`；可选 `expect` | 秒级~几十秒（池子相关）；置换 2000 次（落库 `baseline.n_permutations` 同源） |
| `distribution@1` | `metric`（`atr_pct`/`momentum_20`/`er_10`）、`universe` | 描述性，不出判定 |
| `head_to_head@1` | `base`、`ref` | 两条腿直接对拍（配对门同 backtest） |

**七槽**（`diff` 的 slot）：`universe` / `signal` / `rank` / `sizing` / `portfolio_risk` / `position_risk` / `execution`。
枚举实际可用模块与库内版本（以代码为准，别背清单）：

```bash
PYTHONPATH=src .venv/Scripts/python.exe -c "
from portfolio.slots import REGISTRY, ensure_builtins
from portfolio import library
from data.storage.db import Database
ensure_builtins(); db=Database('data/trend_quant.db')
for s in ('universe','signal','rank','sizing','portfolio_risk','position_risk','execution'):
    print(s, sorted({f'{m.name}@{m.version}' for m in REGISTRY.list(slot=s)}))
print([ (st['id'], [v['id'] for v in library.list_versions(db, st['id'])]) for st in library.list_strategies(db, include_retired=True) ])
"
```

现池概况：`base-v1@1`（全池 874 标的、无组合风控）、`blank-base@1`（创建型）、7 条 `bench-*` 基准、`bench-60-40@1/@2` 等。

## 4. 成本预算（决定怎么设计实验）

| 场景 | 实测耗时 |
|---|---|
| ETF 池（202 只）× 10 年 × 1 腿 | ~7 s |
| 全池（874 只）× 10 年 × 1 腿 | **~105-115 s**（N4 修复后；此前 17-20 分钟） |
| 改进型 diff **带数值参数** | 腿数 ×3（平台自动补 2 个高原探针：选定值 ±20%） |
| walk_forward 4 折 | 4 折 × 2 腿（拼接 + 折间诊断） |

**做法**：先用 ETF 池或短窗口（如 2022-2024）冒烟确认能跑完，再上全池全样本；模块互换类 diff **不带数值参数**可免探针成本。

## 5. 判定与统计口径（不要误读）

平台 `confirmed` 的实质条件（`src/research/verdict_rules.py`）：
ΔSharpe > `min_delta_sharpe`(0，仅初筛) + **配对 t ≥ max(1.645, t₀.₉₅(n−1))** + **DSR_on_diff > `min_dsr_on_diff`** + plateau 非孤峰 + regime 无塌陷（任一段 ΔSharpe ≤ −0.3）。

必须知道的四个口径事实：

1. **`min_dsr_on_diff` 现为 0 ⇒ DSR 门恒真**，平台**没有任何多重检验折扣**；evidence 里 `dsr_gate_binding=false` 就是如实标注。真正的门槛只有"一次未校正的单尾 5% 配对 t 检验"（+regime+plateau）。
2. **plateau**：`peak`（真孤峰）否决；`unknown`（邻域点 <2，证据不足）**现在也否决**；`None`（模块互换类 diff 无参数可扰动）放行但留 `plateau_evidence_absent` 告警。
3. **配对显著性作用在"差序列"**：10 年日频下 ΔSharpe≈0.2 → t≈0.63，**检不出**；差序列口径的检出下限约 0.5。所以"方向对但 t 不够"是常态，判 inconclusive 不是异常。
4. **事件类证据偏乐观**：event_study 的簇结构膨胀未完全消除（名义 5%、实测拒绝率 ~17.5%），且 <10 个事件日不出判定；**不要把 event 的 confirmed 当强证据**。

另：课题 FDR 只对"能出 p 的实验"做、只作建议；平台**不做跨实验 p 值合并**（独立性不成立）。

## 6. 看板与页面（Web，`http://127.0.0.1:8000`）

| 页面 | 路由 | 作用 |
|---|---|---|
| 标的看板 | `/subject-market` | 按 L1/L2/L3 分类的趋势看板（前端接口 `/subject-market/api/dashboard`） |
| 标的查看 | `/market-view` | 单标的日/周/月 K + 指标 + 自选/持仓（`/api/symbols`、`/api/daily?symbol=`、`/api/my-trades?symbol=`） |
| 批量回测 | `/batch-backtest` | 全池 × 多策略批量回测与批次对比 |
| 策略管理 | `/rule-backtest` | 规则策略的编辑与单标的回测 |
| 投研台账 | `/research-ledger` | 课题/实验/判定 + 报告 JSON（`/research-ledger/experiments/<id>/report.json`）+ 确认判定 / 关题 / 发放 holdout token 的界面 |
| 标的管理 | `/instruments` | 标的池、分类、ETF 成分 |
| 手工交易 | `/manual-trade` | 人工交易记录 |

**鉴权**：全部页面都要登录（AuthWall 对页面 303 跳 `/login`、对 `/api` 返 401；豁免仅 `/login`、`/api/auth/login`、`/static`、`/favicon.ico`、`/mcp`）。因此：

- 有浏览器：用 `browser-use` / `web-gui-tester` 技能打开页面（登录口令请让用户提供或用户自己操作）。
- **无口令时读数据的三条替代路径**（推荐给 AI）：
  1. MCP 工具：`dashboard(category, detail, mode)`（就是标的看板的服务端实现）、`symbol_detail(symbol, days)`、`open_positions()`；
  2. 直接读库（只读连接）：`dashboard_snapshot.payload`（盘中快照）、`engine_daily_nav`、`indicator_daily`、`market_data_qfq`、`batch_backtest_runs/cells`；
  3. 文件：`exports/`（如有导出）、`logs/app/app.log`。

### 6.1 「以往的看板」怎么查（快照表不存历史）

`dashboard_snapshot` 是**单行覆盖写**（`id=1` UPSERT）→ 只有最新一份快照，没有历史。要看历史状态，读这些表：

| 想看什么 | 读哪里 |
|---|---|
| 某标的在历史某日的价格/趋势/指标 | `market_data_qfq(symbol, time)`、`trend_daily`、`indicator_daily`、`trend_rolling_daily`（后两者带 `data_version`，可判断是否陈旧） |
| 过去某次回测的净值/成交/未成交 | `engine_runs`（血缘：`config_hash`/`data_version`/`git_hash`）→ `engine_daily_nav` / `engine_fills` / `engine_unfilled` / `engine_positions`（**join 必须带 `run_id`**，见 §8 第 2 条） |
| 过去某批批量回测的结果与对比 | `batch_backtest_runs` → `batch_backtest_cells`（逐标的逐策略指标）+ `batch_backtest_symbol_features` |
| 历史手工交易与盈亏 | `manual_trades` |
| 历史投研结论 | `research_*` 台账（§0.1 的 `ledger`）+ `research/topics/` 文件 + `docs/` |

```bash
# 例：某标的最近 5 个有数据的交易日（只读）
PYTHONPATH=src .venv/Scripts/python.exe -c "
import sqlite3; c=sqlite3.connect('file:data/trend_quant.db?mode=ro',uri=True); c.row_factory=sqlite3.Row
for r in c.execute(\"select time,close from market_data_qfq where symbol='510300.SS' order by time desc limit 5\"): print(dict(r))
"
```

## 7. 健康度自查（先查再信任何"最新"数字）

```bash
# 服务在不在（200/303 = 活；401 = 活的但未登录）
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/login
# 进程启动时间 = 正在运行的代码版本（uvicorn 起于何时）
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Select ProcessId,CreationDate,CommandLine | Format-List"
```

```bash
# 数据新鲜度 / 调度 / 孤儿（只读）
PYTHONPATH=src .venv/Scripts/python.exe -c "
import sqlite3; c=sqlite3.connect('file:data/trend_quant.db?mode=ro',uri=True); c.row_factory=sqlite3.Row
for t in ('market_data_raw','market_data_qfq'):
    print(t, c.execute(f'select max(time) m from {t}').fetchone()['m'])
print('jobs', [dict(r) for r in c.execute('select job_type,run_date,status,created_at from job_runs order by rowid desc limit 5')])
print('running runs', c.execute(\"select count(*) from engine_runs where status='running'\").fetchone()[0])
print('snapshot', c.execute('select kind,computed_at from dashboard_snapshot order by rowid desc limit 1').fetchone())
"
```

**2026-09-26 21:53 的实测状态（作为基线参考）**：
- 服务在跑（uvicorn 127.0.0.1:8000），但**进程启动于 09-23 17:19** → 审查循环 R11 之后的所有修复都未生效；重启才会加载新代码，**重启时 startup sweep 会把 `running` 孤儿实验/run 收割为 failed**。
- 日线数据卡在 **2026-09-23**（缺 09-24、09-25 两个交易日）；周/月线里的 09-24 行是**快照行（盘中价）**不是定型行。
- 取数故障：`logs/app/app.log` 里 `tickflow ... /v1/klines timed out`（单次 ~130 s × 2 次重试 ≈ 4.4 分钟/标的）；09-26 有 202 个标的失败、**0 个成功**。供应商域名本身可达（本机实测 `/`→404、`/v1/klines`→401，均 <0.5 s）→ 问题在**带鉴权的请求**（配额/限流/参数），**重启服务不解决**。

## 8. 血泪清单（读数字/写查询前先看）

1. **`engine_fills.fill_price` 含滑点**，不是当日收盘价 → 拿它算涨跌幅会得到假的"贴板成交"（实测 41 笔假阳性）。
2. **join 引擎子表必须带 `run_id`**：`order_id` 只在 run 内唯一（`O-00001` 出现在 47 个 run）→ 忘带约束会静默放大行数（实测 14.5×）并张冠李戴。
3. `mc_bands.max_drawdown` 是**加性 cumsum** 路径上的回撤，可以 < −100%（E0011 实测 −199.5%），不是回撤；`final_equity.low` 可为负。
4. walk_forward 的"拼接"指标不是任何单条策略路径的指标（各折独立重启资金）→ Δ回撤尤其别直接读。
5. 研究期间**不要在同一工作区改代码**：run 血缘带 `-dirty+N` 说明口径不在任何提交里；并行开发会让"同一实验的两条腿"落在不同代码版本上（T001 的 E0002 就吃了这条）。
6. 生产库是 **append-only**：`UPDATE/DELETE` 会被触发器 ABORT；写操作一律走服务面。
7. 触碰 holdout（≥2025-01-01）**必须由人发 token**（Web 投研台账页或服务面），AI 不能自授权；CLI `--token` 只能传人给的。
8. 全池参数类实验成本 ×3（高原探针）——别在没冒烟的情况下直接上全池。
9. 复用别人（或历史）的实验前先看 `is_reproduction` / `attempt_index` / `error`：工程失败与复现都不计新尝试。
10. `research/topics/` 不在版本控制里 → 交付时把结论/报告副本写进 `docs/`。

## 9. 已知未闭合项（2026-09-26，影响你的判断）

- event_study 簇膨胀未完全校准（只有"最小事件日门"兜底）；周/月 K 的 qfq 与本地日 K 聚合口径不一致；`instrument_metadata.start_date` 全 NULL → "新股无涨跌幅限制"不生效；ST ±5% 幅度未建模；成交价未做 tick 取整、过户费未计。
  **其中「周/月 qfq 口径」「tick 取整」「过户费」三类一旦修好会改变全部历史回测数字**——属"重定基线"范畴，改之前不要拿旧数字与新数字直接比。
- DSR 阈值（`min_dsr_on_diff`）与 plateau 的 low_confidence 是否应阻断 confirmed：待用户裁决。
- 生产库 147 条历史噪声（读取面已清噪、入库行未改）。
- 审查循环 `docs/26-09-23-投研基建开发/review/loop-review-ds4f/` R25 未闭合；外部复核结论见 `docs/26-09-26-首次投研任务-仓位管理/2026-09-26-外部复核发现与处置记录.md`（含"哪些'已修'其实没修"的清单）。

## 10. 留痕与交付（AI 侧纪律）

1. 每个实验的 `hypothesis` 要写成**可否证**的陈述，方向与 `spec.expect` 一致；`reasoning` 写清"结论来自哪个 evidence 字段"。
2. 过程写 `research/topics/<课题>/RESEARCH_LOG.md`（逐实验：配置、耗时、结果、机制验证、教训）；问题单独编号（B=阻塞、N=非阻塞）。
3. 报告里的每个数字都要能追到台账（run_id / evidence 字段 / report.json），**不要手抄**；引用统计量时带上 `n_pairs`、`t_stat`、`dsr_gate_binding` 等限定语。
4. 结论只按平台建议或**降格**；不要声称"已校正/已校准"（见 §5 的四条）。
5. 关题后结论冻结；后续复现只更新审计面（实验表追加行），不改结论——如与冻结摘要口径冲突，在 TOPIC.md 顶部加注记说明。
