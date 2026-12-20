# 一期沪深股票与当前 ETF 全量扩容实施计划

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在当前生产行情库中，以简单、幂等、可断点续跑的方式补齐沪深股票和筛选后 ETF 的历史行情、复权、周/月与指标，并建立暂不填数的历史 ST 表。

**Architecture:** TickFlow 是唯一行情与复权来源，Tushare 以后只补历史 ST。现有标的只补缺失日期，新标的先 disabled、成功回填后再启用；raw 为价格真源，qfq 由现有统一实现生成。ETF 主数据全量保留，只有现有已启用或通过流动性筛选的新产品补完整历史。

**Tech Stack:** Python 3.12、SQLite WAL、FastAPI、TickFlow SDK、pandas/numpy、pytest。

---

## 1. 固定范围

- 包含：沪深当前股票、2012 年起有交易历史的退市沪深股票、当前存续 ETF。
- 排除：北交所、摘牌 ETF、LOF、可转债、REITs、普通债券、分钟行情。
- ST：只建 `stock_st_daily`，暂不补数据，不接当前 ST。
- 不设置 `research_only`，不设置投研转生产；当前标的使用同一生产库。
- 按用户要求直接在当前库追加，不额外创建备份；通过临时库测试、幂等写入、分批和检查点控制风险。

## 2. 已实测规模

- 当前沪深股票 5,224 只；退市池 350 只，和当前池有 2 个重叠代码。
- 当前 ETF 1,744 只；其中现有已启用 ETF 保留，新 ETF 经筛选后补历史。
- 日更上限为 `5,224 + 入选 ETF`；退市股票不进入日更。
- 股票原始日 K 约 1,300–1,600 万行；入选 ETF 全历史数量以筛选结果为准。
- raw+qfq 总量按约 3,000–4,000 万行预留；实际以回填报告为准。

## 3. 最小表结构改造

### 3.1 历史 ST 表

`stock_st_daily` 只包含 `symbol + trade_date` 主键。出现记录即当日 ST；在已完成补齐的范围内无记录即非 ST；超出覆盖截止日不判断当前 ST。

- 不改 raw/qfq 行情表；
- 不新增 `stock_st_coverage`；
- 后续 ST 回填时在现有 `app_config` 保存覆盖起止日期；
- ST 查询由统一数据门面承担，上层不需要手写 join。

### 3.2 标的生命周期

`instrument_metadata` 只新增 `list_status`，默认 `L`，退市为 `D`。日更过滤 `D`；不新增投研用途字段。

新标的一律先 `enabled=0`。只有成功回填且符合范围/ETF 筛选规则的新标的才在激活步骤改为 1；已有 enabled 标的不降级。

## 4. 标的获取与 ETF 筛选

1. 读取 TickFlow `CN_Equity_A`，删除 `.BJ`。
2. 读取 `CN_Equity_A_Expired`，与当前池去重。
3. 读取 `CN_ETF`，不请求不存在的摘牌 ETF 池。
4. 经 `core.symbols` 统一 `.SH→.SS`，与本地已有标的发生成并集。
5. 批量读取名称、类型和上市日期，写入 `data/ops/market_expansion/universe_manifest.json`。
6. ETF 现有 enabled 标的全部保留；新 ETF 需上市至少 120 天、近 20 行平均成交额 ≥5000 万且至少 15 天有成交。
7. ETF 短窗口读取不写行情；结果写入 `etf_screening_latest.json`。
8. 没有可靠 `index_code` 时不按名称猜同指数；同指数代表去重待可靠映射后执行。

## 5. 实际执行链路

入口：`scripts/expand_market_universe.py`。

1. 同步三池标的，新增标的 disabled。
2. 只读获取 ETF 短窗口并筛选；现有 enabled ETF 不受筛选影响。
3. 复用 `DataService.backfill_daily_histories`：批量 raw → 批量因子 → 本地 qfq。
4. 对成功且有行情的代码整段生成滚动周/月趋势。
5. `update_pool_periods(sync_factors=False)` 补周/月，因子不重复同步。
6. 按 100 只分块调用统一指标重建，写入 indicator/trend 缓存。
7. 激活成功的新当前股票、入选 ETF 和符合 2012 边界的退市股票；失败/空数据保持 disabled。
8. 退市后停止日更，但历史永久保留；当前股票/ETF 后续走同一日更。

全程不直接写供应商 SQL，不改指标公式，不持久化盘中合成日 K。

## 6. 进度、速度与 ETA

进度文件：`data/ops/market_expansion_progress.json`。

每阶段记录：总数、已完成、成功、失败、当前代码、当前批次、已写行数、最近 15 分钟速度、累计速度和 ETA。文件使用临时文件替换，避免定期汇报读到半份 JSON。

现有生产池启动补偿与全量扩容分开报告；全量未开始时不得把现有池数量当作全量完成数。定期汇报任务 ID：`schedule-870e1517-2cc5-4adc-b589-ead21573fd35`，全部完成后删除。

## 7. 测试与验收

- `tests/unit/test_stock_st_schema.py`：表在 legacy/production/market_snapshot 中存在，research 台账不拥有；同一证券同日不能重复。
- `tests/unit/test_market_expansion.py`：排除 BJ、重叠去重、新标的先 disabled、日更排除退市、ETF 筛选、回填后激活、现有 enabled 保留。
- 回归命令：`.venv\Scripts\python.exe -m pytest tests/unit/test_market_expansion.py tests/unit/test_stock_st_schema.py tests/unit/test_instrument_catalog.py tests/unit/test_instrument_display.py tests/integration/test_research_separation_db.py -q`。
- 先用 `--limit` 做受限真实写库批次，检查 raw/qfq、滚动趋势、周/月、指标及进度文件，再运行全量。
- 全量完成后按资产类型、生命周期、首末日期和最近交易日对账；失败清单必须可见，不能以主任务结束代替数据完整。
- 现有 golden 测试继续通过；同一冻结输入下结果不得改变。

## 8. 日更性能边界

- 现有业务逻辑不变，只扩大标的范围。
- 一次性历史回填复用现有批量链路；正式全量先用 50 只/批，避免全历史超大响应。
- 后续日更若仍逐只处理过慢，再单独把网络获取改为批量，初始有界并行 2 路；SQLite 保持单写者、分块事务。
- 盘中任务不因为一期扩容而改变频率或计算公式；如未来需要全市场盘中扫描，再独立评估。
- 当前不追求通过改写历史或并行写库来换速度。

## 9. 完成定义

1. 标的范围、ST 空表、ETF 筛选结果均已落库/留档；
2. 入选标的的 raw、因子、qfq、滚动趋势、周/月和指标均完成；
3. 全量数量、失败、缺日和最近交易日覆盖通过只读对账；
4. 新增失败或空数据标的未启用，现有标的不受影响；
5. 日更可以持续处理当前池，且进度、速度、失败和 ETA 可观察。
