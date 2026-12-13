# 核心服务与本地投研分离改造方案（v3 定稿）

> 日期：2026-12-13
> 状态：v3.1 本地实施与两份独立审查修复完成，最终复验通过；线上部署未执行。
> 目标：一个 Git 仓库、两个独立应用、两套独立数据库；线上不再运行投研，本地投研使用独立 Research SQLite，线上线下数据库不做双向同步。
> 实施说明：本地改造按第 10 节唯一阶段清单完成；本文没有附加补丁或第二套阶段表。
> 验收记录：终审修复后最终全量 pytest 1920 passed；改动文件 Ruff 与 git diff --check 通过；双库七槽黄金摘要与改造前一致；research_app 真实 HTTP 冒烟通过。

**Architecture:** 共享基础代码与 Strategy Runtime 包，分别装配 trend-quant-core 和 trend-quant-research。研究治理、研究回测证据和研究策略候选归 Research SQLite；线上用户、行情、交易、调度和交互回测归 Production SQLite；行情输入采用本地只读或不可变快照，策略运行能力作为以后可选的公共包。
**Tech Stack:** Python 3.11+、FastAPI、SQLite、Gateway / Backtester / ResearchService / Rule Backtest、Jinja2、pytest。

---

## 1. 背景、目标与非目标

### 1.1 当前问题

当前主应用、ResearchWorker、研究路由、研究 MCP、CLI、回测引擎和策略库共用 data/trend_quant.db，造成：

- 线上暴露投研入口和实验执行能力；
- 本地课题、实验、verdict、回测证据和策略版本与线上核心数据混合；
- 本地研究数据难以通过 Git 或数据库同步到线上；
- 线上用户只需要核心功能，不需要本地投研；
- 本地行情可能落后于线上，但本地旧数据严禁回写线上。

### 1.2 目标

1. 一个 Git 仓库、两个独立部署和启停的应用；
2. 本地投研使用独立 Research SQLite；
3. 线上默认关闭投研，不影响核心功能；
4. 研究输入行情可只读本地库或使用不可变快照；
5. 本地研究数据、实验历史和本地行情不回写线上；
6. 七槽策略运行能力保留为可复用包，以后可接回线上；
7. 历史课题默认轻量登记、按需重跑，不以全量历史搬迁为上线前置；
8. 历史实验、策略血缘、数据版本和回测 golden-master 保持可用。

### 1.3 非目标

- 不拆两个 Git 仓库；
- 不引入微服务、RPC 或第三个 Strategy Runtime 服务；
- 不做线上线下数据库双向同步；
- 不重写七槽回测引擎或改变其数值语义；
- 不自动发布研究策略或动态模块到线上；
- 不删除历史研究表、旧数据库或线上核心功能；
- 不保留 research_* MCP 通道，Agent 统一通过 research 技能 + CLI 执行投研。

---

## 2. 当前事实与约束

### 2.1 当前代码耦合

- src/app/main.py 无条件初始化 ResearchWorker / ResearchService 并挂载研究路由；
- src/trend_mcp/server.py 无条件注册研究工具，无 Worker 时有同步执行路径；
- scripts/research_cli.py 直接连接默认库，存在主动执行和晋升入口；
- src/gateway/service.py 当前同一 DB 负责行情读取与 gateway_audit 写入；
- src/portfolio/backtester.py 当前同一 DB 创建 Gateway 与 EngineStore；
- src/portfolio/live.py 按 version id 读取 config_yaml 并生成每日清单；
- Database(...) 初始化会执行整套建表与迁移，不能只改路径就得到研究专用库。

### 2.2 当前数据事实

- research_runs = 653，其中 627 条关联 engine run，26 条为非引擎实验；
- engine_runs = 647，其中 627 条被研究链接，另有 20 条未关联 backtest，多数为研究/开发验证运行，不是线上交互回测；
- 当前没有 live engine run；
- 当前主库缺少 research_charters、research_batch_protocols、research_protocol_cells、research_experiment_protocol_links、research_reviews；
- PRAGMA user_version = 0，schema 版本和实际迁移必须单独核对；
- 真库另有 stock_category_archive（276 行），以及 portfolio_backtest_runs、position_strategies 两张历史遗留空表，迁移白名单需明确。

### 2.3 不能破坏的主功能

- 行情、标的、手工交易、交互回测、批量回测、认证；
- 日更、备份、行业同步、盘中快照、周/月当期 bar 刷新；
- 七个基础 MCP 工具；
- rule_backtest / batch_backtest 独立旧栈；
- 共享指标、趋势、写冻结和 backtester 内部函数；
- live_daily_list 作为以后可选的策略运行能力。

不能用 TREND_QUANT_DISABLE_SCHEDULER=1 代替投研开关。

---

## 3. 目标架构与方案选择

架构图见[双应用模块与信息流架构图](../architecture/research-core-separation.html)。

### 3.1 两个应用

| 应用 | 部署位置 | 主要职责 | 数据库 |
|---|---|---|---|
| trend-quant-core | Linux 线上 | 行情、看板、用户、手工交易、交互回测、基础 MCP、核心调度 | Production SQLite |
| trend-quant-research | Windows 本地 | 课题、实验、判定、研究看板、研究 CLI 与文件、七槽研究回测、报告；不提供研究 MCP | Research SQLite |

### 3.2 两个共享代码包

| 包 | 内容 | 当前使用方 | 以后使用方 |
|---|---|---|---|
| 基础共享包 | core 指标、趋势、日历、符号、通用数据接口 | 两个应用 | 两个应用 |
| Strategy Runtime | 七槽配置、模块注册表与回测；每日清单属于 Production 适配器 | 本地投研 | 线上需要 live_daily_list 时接回适配器 |

Strategy Runtime 是代码包，不是第三个网络服务。

### 3.3 三种数据边界

1. Production SQLite：线上权威数据，不接受本地投研写入；
2. Research SQLite：本地研究权威数据，不同步到线上；
3. 行情只读输入／快照：本地只读或线上单向导出到本地。

### 3.4 方案选择

| 方案 | 决策 |
|---|---|
| 仅关闭线上投研入口 | 作为第一阶段，不作为终态 |
| 单仓库双应用 + Research SQLite | **采用** |
| 两个仓库、两个独立项目 | 不采用，避免共享实现漂移 |
| 定期复制整库到线上 | 禁止，会覆盖线上用户、行情和任务 |
| 历史课题轻量登记 + 按需重跑 | **默认历史处理方式** |

---

## 4. 数据归属与历史处理

| 数据/功能 | 稳态归属 | 默认历史处理 |
|---|---|---|
| research_sessions/id_seq/topics/experiments/runs/verdicts | 新 Research SQLite | 默认只生成 legacy 清单；可选完整迁移时保留原 ID 与 id_seq |
| research_charters/batch_protocols/protocol_cells/experiment_protocol_links/reviews | 新 Research SQLite | 当前主库无这些表时只建空表，不虚构历史 |
| research_legacy_links | 新 Research SQLite | 保存新旧课题、实验和策略版本的审计映射 |
| holdout_tokens/module_drafts | 仅本地 Research SQLite | holdout 不自动继承；动态草稿仅本地使用，不上线执行 |
| 研究关联 engine_* | 新 Research SQLite | 仅可选完整迁移时按 run_id 整组复制六表 |
| 其他 engine_* | 不自动归类 | 20 条未关联 backtest 多为研究/开发验证，可选完整迁移时人工分箱 |
| gateway_audit | 按 run_id / experiment_id 归属 | T012-OFFLINE-* 等特殊行按人工清单归入研究 |
| portfolio_strategies/versions | 主库保留权威；研究按需重建 base | 默认不复制完整策略库；需要时按 manifest 导入指定版本及依赖 |
| 行情 raw、复权因子、日/周/月表、ex_factors | 主库权威，研究只读或快照 | 不双向更新；快照保留原 data_versions |
| indicator/trend 缓存 | 主库保留；研究复制匹配版本或重建 | 精确复现旧 run 时优先复制原缓存 |
| instrument_metadata/categories、stock_industry、etf_constituents | 主库保留；研究只读或快照 | universe 与分类过滤共用 |
| stock_category_archive | Production SQLite | 不进入研究快照 |
| app_config | 按 key 和调用方拆分 | research.* 归研究；portfolio.live_* 归主库；strategy/sw2021_tree 只读复制且禁止自动 seed |
| users/sessions/manual_trades/job_runs/dashboard_snapshot/portfolio_live_lists | Production SQLite | 真实用户、交易、调度和实盘状态不迁移 |
| rule_strategies/batch_backtest_* | Production SQLite | 独立旧栈，不经过 research_runs |
| portfolio_backtest_runs / position_strategies | 历史遗留空表 | 迁移校验白名单，不纳入目标 schema |
| research/ 文件、docs、外部资料、图表、PDF | 本地文件或制品库 | Git 管代码与精选文档，制品用 URL + SHA256 |
| venv、scripts/temp/plot-venv、research/data/trend_quant.db | 环境或待清理临时资产 | 不属于课题；在阶段 0/6 单独清理或归档 |

---

## 5. 代码结构改造

### 5.1 应用工厂与默认安全

- 将核心装配改为 create_app(research_enabled=...)，避免 import 时固化开关，支持同一 pytest 进程测试开/关两态；核心 MCP 只保留七个基础工具，不接受研究开关。
- 过渡期默认 TREND_QUANT_RESEARCH_ENABLED=1；本地 research_app 验收后，核心应用默认改为 0，后续可移除核心投研装配。
- live_daily_list 使用独立 TREND_QUANT_LIVE_LIST_ENABLED=0，不与投研开关联动。
- 评估移除 src/__init__.py 中 from app.main import app 的导入期装配副作用。

### 5.2 Linux 核心应用

- 关闭 ResearchWorker / ResearchService、研究路由、研究导航和 queued 补投；研究 MCP 代码一步删除，不保留关闭态适配器；
- 保留核心 Web、基础 MCP、交互回测、用户功能与核心调度；
- 禁止研究路由通过默认库 fallback 重建 ResearchService；服务只从 request.app.state 获取；
- 实际更新线上 .env 并重启，deploy.sh 同步承担新机模板生成，不能只改 .env.example。

### 5.3 本地 trend-quant-research 应用

新建 src/research_app/main.py，装配独立 ResearchService/Worker、研究路由和研究 CLI，**不初始化核心 get_db() / db_module._db_instance，也不装配研究 MCP**。

运行契约：

- 路由通过 request.app.state 获取服务，禁止 from app.main import app 反向导入核心应用；
- 默认只监听 127.0.0.1:8001，避免与核心 dev 8000 冲突；单机可信环境不使用登录墙；
- Agent 统一通过 research 技能 + research_cli.py 执行投研，不再提供 research_* MCP；核心基础 MCP 与 token 配置仅服务于线上核心功能；
- 复用 web/static，新建 research_base.html，不含核心导航、退出按钮和日更轮询；根路径 / 重定向到 /research-ledger；
- 研究台账移除 portfolio_live_lists 查询和实盘清单表格；将来启用时由核心应用展示；
- Research SQLite 不包含 users/sessions，禁止复用核心 AuthWall 用户查询。

---

## 6. Schema、Database 与双库调用边界

### 6.1 Schema 与只读连接契约

扩展已有 src/core/paths.py，增加：

- TREND_QUANT_RESEARCH_DB_PATH=data/research/trend_quant_research.db
- TREND_QUANT_RESEARCH_MARKET_DB_PATH=<本地行情库或快照路径>
- TREND_QUANT_RESEARCH_TOPICS_DIR=data/research/topics

src/data/storage/schema.py 统一声明 SCHEMA_CORE / SCHEMA_PRODUCTION / SCHEMA_RESEARCH / SCHEMA_MARKET_SNAPSHOT。

Database 构造函数显式支持：

~~~text
Database(path, schema_profile="legacy", readonly=False, immutable=False)
~~~

规则：

1. legacy 保留迁移期行为；各 profile 的 DDL 和 _migrate_schema() 都分段执行，只处理该 profile 拥有的表，避免研究库缺 users 等表时崩溃。
2. readonly=True 使用 URI mode=ro、PRAGMA query_only=ON，跳过 _init_tables() 与 _migrate_schema()，不执行 PRAGMA journal_mode=WAL、DDL 或 commit。
3. **本地 WAL 行情库**：使用 mode=ro + query_only=ON，不能用 immutable=1；保留 -wal/-shm 侧文件，允许其他进程更新。
4. **冻结快照**：先 VACUUM INTO 形成一致文件，再用 mode=ro&immutable=1；禁止原地覆盖，使用版本号路径和显式切换。
5. get_strategy_config(db=None) 支持显式传 db；传入 readonly 库或 research 模式时只读、不自动 set_config。核心应用首次启动空库仍允许正常 seed。
6. indicator_store 在研究路径下显式使用 market_db，不回落全局 get_db()；其本身无写库操作。

SCHEMA_MARKET_SNAPSHOT 默认仅包含：

- market_data_qfq、market_data_raw；
- instrument_metadata、stock_industry、data_versions、trend_daily、trend_rolling_daily；
- ex_factors、instrument_categories、etf_constituents、indicator_daily 和必要只读配置属于读取闭包；其中 indicator_daily 可保留空表而不复制大缓存。

默认排除 engine_*、休眠 *_fitted、batch_backtest_*、users/sessions/manual_trades/job_runs/dashboard_snapshot 和实盘状态。表结构与数据复制白名单分离：ex_factors/indicator_daily 缺表会破坏 tradability/live fallback，不允许直接省略。线上历史 engine_* 只在观察期和离线冷备校验通过后，另行讨论清理与 VACUUM。

### 6.2 双库调用边界与统一传递约定

统一约定 module.runner(db, experiment, ctx) 通过 ctx["market_db"] 传递只读行情库；缺省 ctx["market_db"] = db 兼容现有单测。ResearchWorker 同时持有 Research SQLite 与 market_db，并透传给运行器和报告层。

| 调用位置 | Research SQLite | market_db |
|---|---|---|
| research/worker.py | 调度、状态和研究写入 | 必须传入 run_experiment，不能只给研究库 |
| research/lifecycle.py / pipeline.py | 保持研究库内查询；pipeline 本无 JOIN，lifecycle 三表均在研究库 | 只需透传，不误判为跨库 JOIN |
| evaluations/_common.py | gateway_audit、研究窗口 | MetadataService/Gateway 读元数据与行情 |
| evaluations/bucket.py / event.py / distribution.py | holdout、报告、研究运行 | 面板和生产指标只读 |
| evaluations/backtest.py / head_to_head.py | seed、holdout、engine、策略库 | 行情与生产指标只读 |
| portfolio/service.py | 策略基线、EngineStore | 新增 market_db 或注入 gateway |
| portfolio/backtester.py | app_config.research.holdout_start 从研究库读 | 面板只读 |
| portfolio/reports.py | 消费研究库持仓快照 | _concentration_series 的 MetadataService 查 instrument_metadata |
| research/recompute.py | 复核运行与研究写入 | 将 market_db 透传给 module.runner |

禁止把“ResearchWorker 只接收 Research SQLite”写成最终设计；它必须同时持有行情连接。禁止把 lifecycle/pipeline 的正常研究库内 JOIN 误诊为跨库 JOIN。

### 6.3 Strategy Runtime 抽取方式

先新建 src/strategy_runtime/ 门面，统一导出配置解析、模块注册和 backtester/service，禁止复制两套七槽逻辑。portfolio.live 与每日清单属于线上策略运行适配层，不进入 Runtime 或研究治理。

### 6.4 多进程与快照管理

- research_app、CLI 和批量运行统一使用 cross_process_frozen()，但需先改造 src/core/run_freeze.py 的现有单文件锁：
  - 改为锁目录 + 每 run 独立哨兵文件，如 data/run_freeze/<pid>-<tid>-<uuid>.lock；
  - file_frozen() 检查目录中是否存在任意未过期锁文件；
  - 同时兼容旧式单文件路径：目录路径扫描锁目录，传入既存单文件时按旧语义检测与处理超时，保持现有回归测试和调用方兼容；
  - 退出只删除本 run 自己的锁，避免实验 A 删除实验 B 的锁；
  - Windows 文件占用和过期锁清理必须有测试。
- **只有直连可写本地 WAL 行情库时才启用跨进程冻结**；连接 immutable=1 冻结快照时，不需要冻结主库写入。
- CLI 增加 --market-db，缺省读 TREND_QUANT_RESEARCH_MARKET_DB_PATH；scripts/create_market_snapshot.py 生成版本化精简快照、SHA256 与 immutable 打开参数；
- 快照采用 market_snapshot_YYYYMMDD_HHMMSS.db 不可变路径，创建后计算哈希，通过环境变量或重连切换，禁止 Windows 下原地热覆盖；
- 不假设 ResearchWorker 会发现其他进程新写入的 queued 实验：CLI 外部登记后必须显式 run <exp_id>，或另设受控的 submit_all_queued 调度；
- 研究库与行情库的备份、冻结和连接切换分别管理。

---

## 7. 线上关闭投研的具体步骤

### 7.1 Web

- 条件导入并挂载 research_ledger；
- 关闭时整个路由返回 404；
- web/templates/base.html 同步隐藏导航；
- 禁止 _service_or_testbed() 在关闭时重新创建研究服务。

### 7.2 Worker

- 整个 ResearchService / ResearchWorker 装配块受开关控制；
- 关闭时不加载 reviewed 研究模块、不补投 queued、不启动 dispatch 线程；
- 保留现有 None 关闭钩子。

### 7.3 删除投研 MCP（一步到位）

- 从 src/trend_mcp/server.py 删除 register_research_tools 的导入和注册；
- 删除 src/trend_mcp/research_tools.py 及其专用测试和文档；
- 保留 dashboard、symbol_detail、calc_stop_loss、calc_stop_loss_batch、list_instruments、open_positions、add_trade 七个基础 MCP 工具及现有 MCP 服务；
- 不设置投研 MCP 分阶段开关，不保留 research_* 备用通道或 fallback；
- research_tools._service() 与同步执行 fallback 随适配器一并移除，研究执行只经 CLI / ResearchService / ResearchWorker。

### 7.4 CLI 的两阶段语义

**阶段 1（单体收口期）：**

- 在 parse_args() 后、创建服务前检查 TREND_QUANT_RESEARCH_ENABLED；
- 复用主应用 dotenv 初始化，防止线上误跑。

**阶段 3（双应用独立期）：**

- TREND_QUANT_RESEARCH_ENABLED 仅控制核心应用；
- research_cli.py 以 TREND_QUANT_RESEARCH_DB_PATH + 拒绝连接 default_db_path() 作为 fail-closed 护栏；路径比较必须使用 Path.resolve() 规范化，防止相对路径或显式 `--db data/trend_quant.db` 绕过；
- 线上 Linux 未配置 Research DB 路径时默认拒绝执行；
- 本地核心默认开关即使翻为 0，也不会把本地 research_cli 锁死。

### 7.5 live_daily_list

目前不需要时：

- 不注册该 job；
- 隐藏清单展示；
- 不设置 portfolio.live_strategy_version_id。

以后需要时：

- 通过 Strategy Runtime 接回；
- 清单展示放在核心应用，而不是投研台账；
- 若策略引用 reviewed 模块，只能在本地投研使用，线上仍需改为内置模块。

---

## 8. 历史课题、ID 与策略基线

### 8.1 默认原则：不为历史数据搬迁阻塞新框架

已有投研数据不要求完整迁移。旧 SQLite、research/topics、docs 和外部制品只读保留作为历史档案；新投研服务可以先上线，再按研究需要重跑历史课题。旧 verdict 不直接继承为新框架 confirmed。

### 8.2 新库 ID 与目录防撞（阶段 2/3 前置）

必须同时做两层隔离：

1. 新 Research SQLite 的 research_id_seq 初始化到历史高水位之上；
2. topics_dir 默认使用 data/research/topics/，与现有 research/topics/ 完全分离，旧目录只读归档。

**真实序列键名与初始值必须按下表设置，alloc_id 会先 value+1 再返回：**

| research_id_seq.name | 初始 value | 首个新 ID |
|---|---:|---|
| research_topics | 100 | T101 |
| research_experiments | 1000 | E1001 |
| research_runs | 1000 | R01001 |
| research_verdicts | 1000 | V01001 |
| holdout_tokens | 100 | H0101-... |

不要使用 topics / experiments 作为序列键名，否则 alloc_id 仍会从 1 开始分配。

### 8.3 legacy 引用的正式落库方式

新增 research_legacy_links 映射表，不只写外部 JSON：

| 字段 | 约束与含义 |
|---|---|
| id | INTEGER PRIMARY KEY AUTOINCREMENT |
| topic_id / experiment_id | 可空，分别 REFERENCES research_topics(id) / research_experiments(id) |
| strategy_version_id | 可空，REFERENCES portfolio_strategy_versions(id)，用于策略基线来源挂接 |
| legacy_topic_id / legacy_experiment_id | 旧库引用 |
| archive_json | 原库、报告、数据快照和制品位置 |
| replay_reason / created_at | 重跑原因与登记时间 |

增加表级 `CHECK(topic_id IS NOT NULL OR experiment_id IS NOT NULL OR strategy_version_id IS NOT NULL)`，禁止全空孤立行；增加 BEFORE UPDATE / BEFORE DELETE append-only 触发器，并将该表纳入 SCHEMA_RESEARCH 与 §4 清单。

标准 CLI 通过 link-legacy / legacy-links 登记和查询映射，ResearchService 负责写入；重跑只产生新 ID。旧 verdict 不直接继承，新旧结论通过链接表对照。

legacy_research_topics.json 仅用于人工审阅，DB 映射才是机器可验收依据。

### 8.4 非种子策略基线的按需导入

library.add_version 强制 parent_version_id 已存在，且版本号按 MAX(version)+1 自增，不能直接单条导入历史 @3。

默认采用 **独立 legacy 基线命名**：

~~~text
legacy-<strategy-slug>-vN@1
parent_version_id = None
experiment_id = None
created_by = legacy_import
~~~

其中 N 表示原版本号；research_legacy_links.strategy_version_id 链接新导入的基线，archive_json 记录原始 strategy_version_id、parent/base 和来源实验。

如果必须逐值复现原策略血缘，才选择另一条路：按祖先链完整导出所有版本并保留原版本号，不能用单条 @3 剥离导入。

### 8.5 重跑规则

1. 在新 Research SQLite 中创建新课题、实验和 verdict；
2. 记录 legacy 映射，使用当前代码和当前数据快照；
3. 需要 holdout 时重新申请 token；
4. 策略 base 从当前已审核版本、种子或按需导入的 legacy 基线获得；
5. 新结论必须标记为新框架重跑结果，不能写成对旧结论的简单确认。

### 8.6 轻量验收

- 历史清单覆盖全部旧课题；research_legacy_links 只覆盖已重跑/已导入子集，并回指清单，不要求为未重跑课题伪造新 ID；
- 新库 ID 不撞号，物化目录不覆盖旧档；
- 重跑后的新旧 ID 引用可查询；
- 非种子 base 有明确的按需导入记录；
- 原库、原报告和原制品仍可只读访问；
- 新框架无需携带历史全量 NAV、订单、成交和持仓即可启动。

### 8.7 什么时候才需要完整迁移

只有必须逐值复现、法律/审计要求完整原始证据链，或新研究明确依赖旧 NAV、成交、持仓或完整策略基线时，才走可选完整闭包迁移。此时才执行停写快照、六类 engine 表闭包、gateway_audit 特殊行清单、完整策略基线、原 data_version 和全部文件资产校验；20 条未关联 backtest 也必须人工分箱。

---

## 9. 策略版本与以后可选的发布

### 9.1 默认状态

本地研究策略版本只是候选，线上不知道、也不使用它。默认不发生任何发布。

### 9.2 发布边界：只允许源码内置模块

**上线策略只允许引用已合入 Git 的内置模块（portfolio/slots/）。**动态 module_drafts 及其数据库内 Python 源码只允许在本地投研环境执行，不随发布包进入线上。

发布流程：

~~~text
本地候选版本
→ 生成发布包（config_yaml + 内置模块版本 + 来源实验 + 冒烟结果）
→ 线上校验 hash、父版本、模块注册与配置解析
→ 人工批准
→ 主库分配 production_version_id
→ 保存 local_candidate_id → production_version_id 映射
→ 可选：设置 portfolio.live_strategy_version_id
~~~

portfolio_strategy_versions.config_hash 有唯一约束：同 hash 重复发布必须幂等复用原版本，不得重复插入。线上策略线与版本写入在同一主库事务内完成。

发布不等于部署；live_daily_list 仍由独立的 TREND_QUANT_LIVE_LIST_ENABLED 和 portfolio.live_strategy_version_id 控制。

---

## 10. 唯一实施阶段清单

### 阶段 0：基线、清理与保护

- 保留并沿用当前未提交的探索控制层代码、测试和文档，直接在当前 master 分支实施，不另开分离分支，不 reset 用户工作；
- 建立一致性备份与恢复校验，记录 schema、data_version、策略版本和 run 清单；
- 盘点并隔离 research/tools/T023_scipy_venv（如存在）、scripts/temp/plot-venv、research/data/trend_quant.db 及侧文件；
- 固化全量测试与 golden-master 基线。

### 阶段 1：线上关闭投研入口

**文件：** src/core/env.py、src/app/main.py、src/trend_mcp/server.py、src/trend_mcp/research_tools.py（删除）、src/app/routers/research_ledger.py、web/templates/base.html、scripts/research_cli.py、scripts/deploy.sh、.env.example 与线上实际 .env；同步删除投研 MCP 专用测试和文档。

**验收：**应用工厂支持开/关两态；研究 MCP 适配器与注册已删除；关闭时投研路由、Worker、Service 均不可用，核心 CLI/基础 MCP 不变；live_daily_list 有独立开关。

### 阶段 2：Schema、只读连接与双库传递

**文件：** src/data/storage/schema.py、src/data/storage/db.py、src/core/paths.py（扩展）、src/gateway/service.py、src/gateway/audit.py、src/portfolio/backtester.py、src/portfolio/service.py、src/portfolio/reports.py、src/research/api.py、src/research/worker.py、src/research/lifecycle.py、src/research/pipeline.py、src/research/recompute.py、src/research/evaluations/*、src/core/strategy_config.py、src/data/indicator_store.py、src/core/run_freeze.py。

**验收：**只读连接不写库、不迁移；各 profile 可独立初始化；worker/评估/报告全链收到 market_db；主库无新增研究写入；并发锁不能互删。

### 阶段 3：本地 Research App、ID 与物化目录

**文件：** src/research_app/main.py、src/research/bootstrap.py、复用 src/app/routers/research_ledger.py、web/templates/research_base.html、web/templates/research_*.html、scripts/research_cli.py、src/core/paths.py、src/data/storage/schema.py、src/research/legacy.py（新建映射服务）与 src/research/api.py；不再创建研究 MCP 入口。

**验收：**仅监听 127.0.0.1:8001；无核心 app 反向导入、无核心全局 get_db、无 live_lists 查询、无核心导航轮询；新 ID 与目录不撞号；legacy 映射可写可查；CLI 使用新护栏。

### 阶段 4：历史课题轻量登记与按需重跑

**文件：** scripts/export_legacy_topics.py、scripts/import_legacy_strategy.py、data/research/legacy_research_topics.json、research_legacy_links 映射与重跑 manifest。

**验收：**旧库和报告只读可用；重跑形成新实验、新 verdict 和映射；不以完整历史数据库迁移作为上线前置。

### 阶段 5：Strategy Runtime 与未来发布接口

**文件：** src/strategy_runtime/、src/portfolio/service.py、src/portfolio/backtester.py、src/portfolio/live.py、src/portfolio/library.py、scripts/publish_strategy_version.py（以后按需）。

**验收：**本地与线上使用同一实现；未启用时线上无七槽运行依赖；以后发布只允许内置模块，config_hash 幂等，发布与启用分离。

### 阶段 6：文件与环境治理

- 将课题目录中的 venv 移出投研数据区，以 lockfile 重建；
- 误放的 research/data/trend_quant.db 已无破坏归档；plot-venv 依赖已冻结到 research/tools/plot_requirements.txt，环境本体与临时残留已清理；
- 统一研究 DB、制品、文档、外部数据和备份目录；
- 更新 CLAUDE、研究技能和部署文档。

---

## 11. 测试方案

### 11.1 应用边界测试

- 同一 pytest 进程可创建开/关两个 app；基础 MCP 工具保持可用；
- 关闭时 /research-ledger 及子路径为 404，导航隐藏，Worker/Service 为 None；
- research_* MCP 工具和注册入口已删除，基础 MCP 工具正常；
- research_cli.py 可独立完成课题、实验、判定、关题和复现；
- 基础 MCP、核心调度、用户功能正常；live_daily_list 独立开关有效；
- 本地 research app 仅监听 127.0.0.1:8001，根路径跳转正确，不触发核心 app import。

### 11.2 数据库与只读契约测试

- 各 schema profile 只创建预期表，_migrate_schema() 不访问非本 profile 表；
- readonly=True 对真实 WAL 库可写副本不执行 DDL、WAL 切换或 commit；
- immutable=1 只允许用于冻结快照，不用于实时 WAL 库；
- Research App 不初始化全局 get_db()，strategy/indicator 读取不自动 seed；
- worker、全部 evaluations、backtest、head_to_head、recompute、build_report 都能透传 market_db；
- 新研究只写 Research SQLite，主库行数不变；
- 快照版本路径不可变，切换连接不覆盖 Windows 打开中的旧文件；
- 多线程/多进程锁文件互不删除，immutable 快照不触发主库冻结。

### 11.3 历史清单与重跑验收测试

- 新 ID 不撞号，topics_dir 与旧归档隔离；
- research_legacy_links 可写、可查、不可改，CLI 与 ResearchService 口径一致；
- 非种子 base 按需导入后 parent/config/source 引用完整；
- 重跑形成新 verdict，不继承旧 confirmed，holdout 重新授权；
- 只有选择完整闭包迁移时，才要求六类 engine 记录、原 data_version、gateway_audit 特殊行和完整策略基线一致。

### 11.4 回归测试

- 全部保留的 research、CLI、Web 与基础 MCP 测试；
- 核心 API、调度、基础 MCP、live 可选路径；
- tests/unit/test_p13_memoized_golden.py 等 golden-master；
- 全量 pytest。

---

## 12. 回滚与风险控制

| 风险 | 控制措施 |
|---|---|
| 线上误开投研 | 核心默认关闭 + 禁止默认库 fallback + 路由/CLI/基础 MCP 测试 |
| 跨库引用失效 | 保留原 ID、迁移 manifest、应用级完整性校验与定期对账 |
| 数据版本失真 | 原始 data_versions 与缓存快照一起复制 |
| 策略撞号 | 线上分配正式版本号，保存本地候选映射 |
| 模块缺失 | 只允许内置模块发布，做线上解析与冒烟 |
| 迁移期间写入不一致 | 停止全部写入并使用一致性快照，不使用单文件热复制 |
| 并发锁互删 | 锁目录 + 每 run 哨兵文件 + 过期清理与并发测试 |
| 新旧 ID/目录覆盖 | 高水位序列、独立 topics_dir、legacy 映射表 |
| 历史不可复现 | 保存 dirty patch、依赖、模块源码和文件制品 |
| 回滚需要 | 各阶段独立可回滚；源库在验收前只读保留 |

---

## 13. 关键 ADR

### ADR-1：一个仓库、两个应用

- 决定：保留单仓库，拆运行装配和数据库，不拆成两个项目。
- 理由：共享指标和七槽实现必须唯一，避免漂移。
- 代价：需要 schema profile、连接拆分和双应用测试。

### ADR-2：Research SQLite 独立

- 决定：研究治理与研究运行证据归本地研究库。
- 理由：消除投研数据与线上核心数据的写入耦合，取消线上同步需求。
- 代价：历史闭包迁移和跨库引用校验更复杂。

### ADR-3：行情只读或版本化快照

- 决定：不持续同步线上行情；常规只读，精确复现用冻结快照。
- 理由：避免大库复制与新旧数据冲突。
- 代价：需要快照导出、版本和缓存一致性管理。

### ADR-4：Strategy Runtime 是共享包

- 决定：七槽能力保留为可复用代码包，线上目前不启用。
- 理由：以后可用较低成本接回 live_daily_list，同时避免形成两套实现。
- 代价：需要先抽门面，再逐步整理依赖。

### ADR-5：策略发布是显式、人工、版本化动作

- 决定：研究候选不自动上线；主库分配正式版本，发布和启用分离。
- 理由：防止研究结论未经兼容性检查直接驱动线上任务。

### ADR-6：历史处理以轻量登记与重跑为主

- 决定：默认不迁移完整历史数据库；旧库只读保留，新框架按需重跑。
- 理由：避免历史数据搬迁阻塞新架构，也避免旧 verdict 被误当作新框架证据。
- 代价：需要重新产生实验结果；确有精确复现要求时才承担完整闭包迁移成本。

### ADR-7：只读连接与写连接在构造契约上分离

- 决定：readonly=True 跳过建表和迁移；WAL 实时库与 immutable 快照使用不同打开方式。
- 理由：只读不是口头约定，不能在打开连接时改变 schema 或 journal mode。

### ADR-8：新库 ID、目录和 legacy 映射同时隔离

- 决定：ID 高水位起步，独立 topics_dir，legacy 引用使用独立映射表。
- 理由：避免新旧课题混号、旧报告被覆盖和“重跑关系只存在文字里”。

### ADR-9：删除投研专用 MCP，Agent 统一走 CLI

- 决定：一步删除 research_* MCP 工具、注册和 fallback，保留核心基础 MCP；Agent 统一通过 research 技能 + CLI 使用 ResearchService。
- 理由：CLI 与投研 MCP 能力重复，删除可减少双通道行为漂移、权限分支、测试和文档维护成本。
- 边界：不删除基础 MCP 服务，不删除 ResearchService / ResearchWorker，不影响已有实验和报告。

---

## 14. 完成定义

只有同时满足以下条件才算改造完成：

1. Linux 线上无投研入口，research_* MCP 已移除，核心用户功能与调度全部正常；
2. 本地投研可独立运行，所有新研究只写 Research SQLite；
3. 历史课题清单完整，旧数据只读可用；需重跑的课题已在新框架形成新证据和新旧 ID 引用；
4. 线上 Production SQLite 未被本地投研写入；
5. Strategy Runtime 为单一实现，线上未来可以低成本接回；
6. 虚拟环境不再属于课题目录，环境和制品可重建；
7. 全量测试、双应用边界测试、只读契约测试和回测 golden-master 全部通过。
