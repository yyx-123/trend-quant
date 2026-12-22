# Performance-Oriented Review Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 让绝对绩效严格遵循新版三档口径，并让独立评审以双向归因、保护条件和可证伪的优化建议驱动后续实验，同时在实验报告中加入同期 ETF 代理市场背景。

**Architecture:** `research.performance` 作为绝对绩效唯一计算真源，评估模块只负责提供完整指标；`research.market_context` 作为同期市场背景唯一组装入口，基准定义复用 `core.benchmarks`。`ReviewAssessment v2` 保留原治理字段，新增绩效诊断与优化指导，旧记录只读兼容。

**Tech Stack:** Python、SQLite 临时库、现有 portfolio/research 服务、pytest、Markdown 研究技能与报告模板。

---

## 全局纪律

- 不运行正式投研实验，不连接可写生产库，不申请或使用 holdout token。
- 不修改 Worker 并行配置；所有测试使用纯函数、合成净值或 tmp-path SQLite。
- 旧实验、旧评审不改写；缺数据必须 `unknown/unavailable`，不得默认为 0。
- 每个任务先写失败测试，再做最小实现；任务结束运行定向测试并只暂存本任务文件。

### Task 1: 新版三档绩效纯函数

**Files:**
- Modify: `src/research/performance.py`
- Create: `tests/unit/test_research_performance_v2.py`
- Update: `tests/unit/test_review_fix_auth_performance.py`

**Step 1: 写失败测试**

覆盖：三维各自 below/potential/qualified/excellent；回撤两个条件 AND；合格三维 AND；潜力“至少二维合格且其余达潜力”；优秀“先合格再三选二”；持仓 `max<=25`；缺最长水下或持仓为 `unknown`；event/bucket/distribution 为 `not_applicable`；旧版已存 grade 不得直接冒充 v2。

核心断言示例：

```python
result = evaluate_performance({
    'annual_return': 0.22, 'sharpe': 1.60, 'max_drawdown': -0.14,
    'max_underwater_days': 60,
}, counts(10), 'portfolio_backtest@1')
assert result['grade'] == 'excellent'
assert result['version'] == 'research_performance.v2'
assert result['dimensions']['drawdown']['grade'] == 'excellent'

legacy = {'performance_grade': 'excellent', 'experiment_summary': {
    'annual_return': 0.30, 'sharpe': 2.0, 'max_drawdown': -0.05,
}}
assert grade_from_evidence(legacy, 'portfolio_backtest@1') == 'unknown'
```

**Step 2: 运行并确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_research_performance_v2.py -q`  
Expected: FAIL，因 `evaluate_performance` 与新版分维度逻辑尚不存在。

**Step 3: 最小实现**

在 `performance.py` 定义 `PERFORMANCE_VERSION='research_performance.v2'`、三档阈值和 `evaluate_performance()`，返回：

```python
{
    'version': PERFORMANCE_VERSION,
    'grade': overall_grade,
    'dimensions': {
        'return': {'grade': '...', 'metrics': {'annual_return': ...}, 'missing': []},
        'drawdown': {'grade': '...', 'metrics': {
            'max_drawdown': ..., 'max_underwater_days': ...,
        }, 'missing': []},
        'sharpe': {'grade': '...', 'metrics': {'sharpe': ...}, 'missing': []},
    },
    'actual_positions': position_count_stats(counts),
}
```

保留 `performance_grade()` 兼容包装，但内部只调用新纯函数；`grade_from_evidence()` 只信任 v2，或从完整新版输入重算，否则 `unknown`。

**Step 4: 运行并确认通过**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_research_performance_v2.py tests/unit/test_review_fix_auth_performance.py -q`  
Expected: PASS；旧测试中只涉及旧阈值的断言按新需求更新，`confirmed+below_potential` 双轨测试仍保留。

**Step 5: Commit**

```bash
git add src/research/performance.py tests/unit/test_research_performance_v2.py tests/unit/test_review_fix_auth_performance.py
git commit -m "feat: add versioned three-dimensional performance grades"
```

### Task 2: 将分维度证据接入实验与摘要

**Files:**
- Modify: `src/research/evaluations/backtest.py`
- Modify: `src/research/evaluations/head_to_head.py`
- Modify: `src/research/evidence_service.py`
- Modify: `src/research/api.py`
- Modify: `src/research/coverage.py`
- Modify: `src/research/conclusion.py`
- Test: `tests/unit/test_review_finisher.py`
- Test: `tests/unit/test_p1a_evidence_readonly.py`

**Step 1: 写失败测试**

用合成 NAV 明确构造 `max_underwater_days`，断言 evidence 同时含 `performance_version`、`performance_dimensions` 和 `drawdown_durations`；默认历史摘要包含紧凑三维状态，当前批包含完整证据；缺指标时显示 `unknown` 而非旧 grade。

**Step 2: 运行并确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_review_finisher.py tests/unit/test_p1a_evidence_readonly.py -q`  
Expected: 新断言 FAIL。

**Step 3: 最小实现**

评估模块复用 `portfolio.reports.drawdown_durations`，将结果传给 `evaluate_performance`；head-to-head 分别生成 A/B 三维状态。`EvidenceService.project_experiment` 增加版本、dimensions、缺失原因与市场背景 locator，不复制长 NAV/持仓序列。Coverage、search_ledger 与 conclusion 不得直接透传旧 grade，统一调用新版派生视图；旧 excellent 不得触发 found_qualified/found_excellent。walk-forward 顶层继续 `not_applicable + folds_only` 且 full_run_report=None，不用拼接 summary 补评级，只对合法逐折证据评级。

**Step 4: 运行并确认通过**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_review_finisher.py tests/unit/test_p1a_evidence_readonly.py tests/unit/test_research_performance_v2.py tests/unit/test_review_fix_auth_performance.py -q`  
Expected: PASS。

**Step 5: Commit**

```bash
git add src/research/evaluations/backtest.py src/research/evaluations/head_to_head.py src/research/evidence_service.py src/research/api.py src/research/coverage.py src/research/conclusion.py tests/unit/test_review_finisher.py tests/unit/test_p1a_evidence_readonly.py tests/unit/test_review_fix_auth_performance.py
git commit -m "feat: expose dimensional performance evidence to reviews"
```

### Task 3: 固定 ETF 代理市场背景

**Files:**
- Modify: `src/core/benchmarks.py`
- Create: `src/research/market_context.py`
- Modify: `src/research/evaluations/backtest.py`
- Modify: `src/research/evaluations/head_to_head.py`
- Modify: 其他具有明确 window 的评估模块（仅在同一 helper 可无重复接入时）
- Create: `tests/unit/test_research_market_context.py`

**Step 1: 写失败测试**

构造临时只读行情库和两条不同走势的 ETF 序列，断言同窗口年化、MDD、最长水下、Sharpe 与既有指标函数一致；510880.SS 缺失时返回 `unavailable` 和 warning，其余项目仍保留；结果 `proxy_type='etf_proxy'`，未来允许 `index` 数据源而不改 schema。

**Step 2: 运行并确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_research_market_context.py -q`  
Expected: FAIL，因 market context 模块尚不存在。

**Step 3: 最小实现**

在 `core.benchmarks` 冻结四个代理及角色：510300.SS/510500.SS 宽基、159915.SZ 成长、510880.SS 红利。`research.market_context` 统一读取 qfq 收盘、构造归一化 NAV，并复用现有 summary 与 `drawdown_durations`，返回：

```python
{
    'version': 'market_context.v1',
    'proxy_type': 'etf_proxy',
    'window': [start, end],
    'items': [{
        'symbol': '510300.SS', 'name': '沪深300ETF', 'role': 'broad',
        'status': 'ok', 'metrics': {...}, 'data_version': ...,
    }],
    'warnings': [],
    'comparability': 'ETF qfq 代理；策略为费后组合，非真实指数全收益',
}
```

市场背景只写入 report/evidence 展示，不传入 `suggest_backtest_verdict` 或绩效阈值。

**Step 4: 运行并确认通过**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_research_market_context.py tests/unit/test_research_performance_v2.py -q`  
Expected: PASS。

**Step 5: Commit**

```bash
git add src/core/benchmarks.py src/research/market_context.py src/research/evaluations tests/unit/test_research_market_context.py
git commit -m "feat: add aligned ETF proxy market context"
```

### Task 4: ReviewAssessment v2 双向归因与优化指导

**Files:**
- Modify: `src/research/review.py`
- Modify: `src/research/api.py`（仅在保存前需要补充真实证据核对时）
- Modify: `src/research/topic_files.py`（仅在物化展示需要时）
- Test: `tests/unit/test_research_review.py`
- Test: `tests/unit/test_review_fix_evidence.py`
- Test: `tests/integration/test_research_exploration.py`

**Step 1: 写失败测试**

定义 `v2_assessment()` 测试夹具，覆盖：缺 performance_diagnosis/optimization_guidance 被拒；三维缺一个被拒；未知 priority 被拒；非 stop 建议缺成功/证伪/guardrail 被拒；`observed` 无 locator 被拒；stop 可空成功标准但理由必填；旧 assessment 已存记录仍能 list/get。

**Step 2: 运行并确认失败**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_research_review.py -q`  
Expected: 新 v2 断言 FAIL。

**Step 3: 最小实现**

新增 `REVIEW_SCHEMA_VERSION='review_assessment.v2'` 和严格字段校验。`performance_diagnosis` 包含 target/focus/三维/priority/归因发现；归因字段为 `dimension + polarity(strength|weakness) + statement + observed|hypothesis + evidence_locators`。`optimization_guidance` 包含 `attribution|optimization|validation|stop`、机制、理由、预期信息、成功/证伪条件、guardrails 和市场背景启发。

保留原六字段与 next_action 枚举。新写必须显式 v2；旧记录读取不重新按 v2 校验，不写迁移脚本。证据 locator/hash 继续由服务回执验证，不能用自报 locator 代替真实读取。

**Step 4: 运行并确认通过**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_research_review.py tests/unit/test_review_fix_evidence.py tests/integration/test_research_exploration.py -q`  
Expected: PASS。

**Step 5: Commit**

```bash
git add src/research/review.py src/research/api.py src/research/topic_files.py tests/unit/test_research_review.py tests/unit/test_review_fix_evidence.py tests/integration/test_research_exploration.py
git commit -m "feat: require optimization-oriented review assessments"
```

### Task 5: 技能、实验报告与人类展示同步

**Files:**
- Modify: `.agents/skills/trend-quant-research/SKILL.md`（保留用户已更新内容，只做定向补充）
- Modify: `docs/plans/2026-12-22-performance-oriented-review-design.md`（若实现细节有确认变更）
- Modify: `scripts/research_report/` 中实际的数据 schema、提取与渲染文件
- Modify: `docs/templates/research-report/` 中实际模板与说明
- Test: 对应 report 测试

**Step 1: 写失败测试/文档断言**

验证报告数据包含 `performance_dimensions` 与 `market_context`，ETF 缺失警告可见；技能不再笼统禁止绩效归因，并要求优势来源、保护条件、预期信息和证伪条件。

**Step 2: 最小实现**

报告新增紧凑同期市场基准表和三维绩效诊断，明确 ETF 代理口径及不可比边界。技能将旧“未达标不得归因”改为“禁止与绩效短板无关的泛化验证；允许目标明确、能指导后续优化的收益/回撤/Sharpe 归因”。

**Step 3: 运行验证**

Run: 报告定向 pytest 与模板校验命令；Expected: PASS，且无缺数据静默通过。

**Step 4: Commit**

```bash
git add .agents/skills/trend-quant-research/SKILL.md docs/plans/2026-12-22-performance-oriented-review-design.md scripts/research_report docs/templates/research-report tests
git commit -m "docs: align reviews and reports with optimization diagnosis"
```

### Task 6: 整体回归与最终审查

**Files:** 只修复上述改动引起的问题，不做无关重构。

1. 运行研究相关测试：`.venv/Scripts/python.exe -m pytest tests/unit/test_research_performance_v2.py tests/unit/test_research_market_context.py tests/unit/test_research_review.py tests/unit/test_review_finisher.py tests/unit/test_p1a_evidence_readonly.py tests/unit/test_review_fix_evidence.py tests/integration/test_research_exploration.py -q`。
2. 运行全量测试：`.venv/Scripts/python.exe -m pytest tests/ -q`。
3. 检查 `git diff --check` 与最终 `git diff`，确认没有真实 DB、正式实验、holdout、Worker 并行配置或用户未授权文件改动。
4. 复核：三档阈值与技能逐字一致；优秀三选二；最长水下字段正确；绝对绩效与 Verdict 双轨；优势和短板都有归因；市场背景不影响判定；旧记录只读兼容。
