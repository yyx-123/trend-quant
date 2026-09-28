# 趋势值状态过滤器信号模块（trend_filter@1）+ 网关周/月趋势值直取

> 日期：2026-09-28
> 状态：已提交（单元测试 1173 全过；模块门检 contract/determinism/prefix_stability 全过）
> 需求来源：T005 投研课题（趋势值三维选股）需要把周/月维度的滚动趋势值接进组合回测引擎——
> 此前引擎只能经 `trend_score_cross@1` 读日线 `trend_score`（网关 `get_production_indicator`
> 硬编码只支持 `name="trend_score"`），周/月维度（`trend_rolling_daily` 的 `w_trend`/`m_trend`，
> 2026-09-13 落库）在投研层不可用。

## 1. 改了什么

| 文件 | 改动 |
|---|---|
| `src/gateway/service.py` | `get_production_indicator` 支持 `name ∈ {trend_score, w_trend, m_trend}`；w/m 走 `db.load_rolling_trend_many(symbols, start=since)`，逐行按 `as_of` 截断（PIT 不变式沿既有口径），NaN（预热期）不产值 |
| `src/portfolio/slots/signal.py` | 新增 `TrendFilterSignal`，注册 `trend_filter@1`（signal 槽） |
| `tests/unit/test_gateway.py` | w/m 直取行为钉（列分派 / as_of 截断 / 预热 NaN 不产值 / 未知 name 拒绝） |
| `tests/unit/test_module_behaviors.py` | `trend_filter` 行为钉（状态入场 / exit_below 负相位退出 / 无趋势带零事件 / 缺数据静默 / indicator choices 校验） |

## 2. 模块语义（为什么是"状态"而不是"事件"）

`trend_score_cross@1` 是**事件**语义：上穿阈值日发 entry、下穿日发 exit。
直接拿它当"长期过滤"有两个问题：① exit 由信号槽日度发出，在月度缓冲轮换骨架下
引入日度退出磨损（T003 E0025 的 abs_momentum 换手 101.7 与 E0028 ma_stop 换手 507
是同一失败形态）；② 上穿事件只在穿越日附近有效，无法表达"持续处于正相位"。

`trend_filter@1` 是**状态**语义（`always_entry` 的条件版）：

- 最新值（≤ 当日，PIT）`> threshold` 的成员**每日**发 entry 候选——候选由
  rank/轮换/组合风控决定买不买，本模块不决定；
- `exit_below` 可选（缺省不发退出）：值 `< exit_below` 当日发一次 exit——
  用于"正相位入、负相位出"的三态滞回开关（入 +9 / 出 −9，中段无趋势区保持持有）；
  不设时退出完全归轮换/风控管，与月度缓冲轮换骨架零冲突。

阈值口径沿相位研究标定（docs/26-09-14-trend-periods）：日 ±5、周/月 ±9。

## 3. 参数域

| 参数 | 类型 | 缺省 | 说明 |
|---|---|---|---|
| `indicator` | string(choices) | `trend_score` | `trend_score`（日）/`w_trend`（周）/`m_trend`（月） |
| `threshold` | number | 5.0 | 入场状态阈值 |
| `exit_below` | number（可选） | 不发退出 | 值低于该阈值当日发 exit |

## 4. 边界与已知口径

- 前缀稳定性门检用桩网关（返回空 dict）探测——真实数据路径的行为由
  `test_trend_filter_state_gating_and_exit`（合成序列）与
  `test_production_indicator_rolling_trend`（临时库）钉住。
- 单侧预热期最新值为 NaN 时不产事件（不入场也不退出）——预热期成员自然缺席候选。
- 停牌日无碍：趋势值序列按 (symbol, time) 物化，`index <= today` 取最近可得值，
  与面板 ffill 口径一致（不存在 ma_cross 那类"停牌后幻影交叉"问题——状态比较无差分）。
