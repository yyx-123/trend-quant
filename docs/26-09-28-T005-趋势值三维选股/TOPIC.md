# T005 趋势值三维选股——长期过滤+动量轮动的回撤治理与夏普冲刺（目标：回撤≤15%、夏普→1）

- 状态：concluded
- 问题：在月度缓冲轮换选股骨架（T003 E0059 形态：全池流动性过滤+252日动量Top10+1/4敞口+vol_target 10/60）上，把日/周/月三个维度的趋势值（trend_score ±5 / w_trend ±9 / m_trend ±9，经 trend_filter@1 状态过滤或三态开关接入）作为入场过滤/开关，能否在 2015-2024 全池把最大回撤从基线 -32.5% 压到 ≤15%，同时夏普比率尽可能逼近 1（基线 0.491）？三个维度哪个贡献最大、过滤与开关哪种接入形态更优？
- 创建：2026-09-28 19:18:32（ai-cli-86d6b22ea119）
- 结论分级：insufficient-evidence
- 结论：【课题回答】趋势值三维（日 trend_score ±5 / 周 w_trend ±9 / 月 m_trend ±9，经新模块 trend_filter@1 于 ed13663 接入组合引擎）在月度缓冲轮换选股骨架上完成 15 实验系统映射（14 个 T005 实验 + 1 个 E0059 复现锚；0 confirmed 全部 inconclusive——差序列配对 t 未过 1.645 门）：(a)【回撤≤15%：达成】交付配置 E0090（全池流动性过滤(1e8)+月三态开关(m_trend>+9入/<-9出)+252日动量Top10+75槽≈13.3%敞口上限+vol_target(10%,60)+月度缓冲轮换）全样本 2015-2024 年化 3.45%/Sharpe 0.546/最大回撤 -14.5%/换手 4.84/Calmar 0.238；三子窗（-14.5/-8.1/-8.2%）与 wf 拼接（-15.0%，口径注记）均 ≤15%。(b)【夏普≥1：未达，结构性归因沿 T003】全样本 0.546（对照 B&H 0.224、E0059 锚 0.491）——低敞口的波动拖累效应把该家族 Sharpe 推至 0.55 邻域，1.0 仍不可达；wf 四折 ΔSharpe +0.062/+0.283/+0.589/-0.269 三正一负无塌陷折（fold3 偏弱如实标注）。【三维响应面】周期单调性成立：月开关（0.509/-24.1%）> 周开关（0.264/-21.0%）> 日开关（0.136/换手37爆炸）；同维度开关>纯过滤（月：同收益回撤浅 4pp）；周维度收益塌入准现金区（年化 2.15%）故日/周均淘汰，月维度为该骨架唯一可用周期。【机制归因】①负相位退出是回撤治理主力：2015 股灾+2018 熊市段强制离场（V1 子窗策略 -14.5% vs B&H -45.6%，+4.2pp/年），代价是牛市少赚（V2 子窗年少赚 9.7pp 但段内 Sharpe 1.334 反超 B&H 1.031）；②敞口-回撤标度近线性（-24.1%@25%→-17.4%@16.7%→-14.5%@13.3%）且 Sharpe 随敞口下降微升（0.509→0.546）；③阈值 ±9 为响应面峰（±6→0.404/±12→0.433）——±9 系相位标定先验非搜索所得，但邻域皆弱、样本内选择风险如实标注；④rank 252 保持占优（126 臂 0.461），vol_target 收紧至 8% 无增益。【保守变体】E0093（52周新高×月正相位双重入场门，all_of）回撤 -9.7%/Calmar 0.263 全场最优但 Sharpe 0.469/年化 2.55%，安全边际优先时可取；口径注记：all_of 退出交集使开关负相位退出失效、退出由月度轮换承担（N14）。【诚实声明】15 实验 0 confirmed、无晋升（E0090 不构成库内策略线）；±9 与 75 槽为样本内选择（DSR 门缺省不生效、多重检验面未校正）；幸存者偏差/费率时代/早期覆盖率（2015-2019 约 1/7 池）见各报告 warnings；holdout 未触碰——E0090 的 2025-2026 样本外检验需用户发放新 token（T003 教训：样本内回撤治理不保证样本外，动量崩溃形态须警惕）；w_trend/m_trend 为滚动锚定口径（与自然周/月拟合表不同，跨口径引用需注意）。

## 平台量化摘要（决策 20）

```json
{
  "effect_sizes": {
    "by_module": {
      "portfolio_backtest": {
        "median": 0.19433643353466934,
        "n": 18
      }
    },
    "direction_consistency": 0.8333333333333334,
    "median": 0.19433643353466934,
    "n": 18,
    "note": "方向一致率 = 与假设（spec.expect）同向的占比（§6.4.2）；median 为跨族混合口径，分族中位数（by_module）才可解释"
  },
  "fdr": {
    "n_excluded": 1,
    "n_tested": 18,
    "still_significant": 0
  },
  "note": "不做跨实验 p 值合并（独立性不成立）；分级建议可降不可升",
  "reproductions": {
    "experiments": [],
    "n": 0,
    "note": "复现（is_reproduction=1）与原件同一份 spec，不进家族/分级（尝试计数与 DSR 同口径）；单列于此供审计（N8：结论面不动）",
    "verdict_counts": {}
  },
  "suggested_grade": "insufficient-evidence",
  "verdict_counts": {
    "inconclusive": 18,
    "no_verdict": 1
  },
  "warnings_aggregated": {
    "bootstrap_band_crosses_zero": 16,
    "coverage_note": 17,
    "fee_era_mismatch": 17,
    "survivorship_bias": 18,
    "survivorship_weighting": 17,
    "trade_details_unavailable": 1,
    "turnover_jump": 16
  }
}
```

## 实验清单

| 实验 | 评估模块 | 状态 | verdict | 标题 |
|---|---|---|---|---|
| E0079 | portfolio_backtest@1 | rejected_intake |  | E1 基线复刻·E0059形态（always_entry+252动量+1/4仓+vol10/60+月度缓冲轮换，全样本） |
| E0080 | portfolio_backtest@1 | verdicted | inconclusive | E2 冒烟·月维度趋势过滤（m_trend>+9，2015-2017短窗） |
| E0082 | portfolio_backtest@1 | verdicted | inconclusive | E3 月维度纯过滤臂·m_trend>+9（E0059骨架，信号替换，全样本） |
| E0083 | portfolio_backtest@1 | verdicted | inconclusive | E4 周维度纯过滤臂·w_trend>+9（E0059骨架，信号替换，全样本） |
| E0084 | portfolio_backtest@1 | verdicted | inconclusive | E6 月维度三态开关臂·m_trend>+9入/<-9出（E0059骨架，全样本） |
| E0085 | portfolio_backtest@1 | verdicted | inconclusive | E7 周维度三态开关臂·w_trend>+9入/<-9出（E0059骨架，全样本） |
| E0086 | portfolio_backtest@1 | verdicted | inconclusive | E5 日维度纯过滤臂·trend_score>+5（E0059骨架，信号替换，全样本） |
| E0087 | portfolio_backtest@1 | verdicted | inconclusive | E8 日维度三态开关臂·trend_score>+5入/<-5出（E0059骨架，全样本） |
| E0088 | portfolio_backtest@1 | verdicted | inconclusive | E9 敞口收缩臂·月三态开关+60槽（1/60×10仓≈16.7%敞口上限，全样本） |
| E0089 | portfolio_backtest@1 | verdicted | inconclusive | E11 阈值高原臂·月三态开关阈值±12（40槽，全样本） |
| E0090 | portfolio_backtest@1 | verdicted | inconclusive | E10 交付候选臂·月三态开关+75槽（≈13.3%敞口上限，全样本） |
| E0091 | portfolio_backtest@1 | verdicted | inconclusive | E12 阈值高原臂·月三态开关阈值±6（40槽，全样本） |
| E0092 | portfolio_backtest@1 | verdicted | inconclusive | E13 排序器对照臂·rank动量126（月三态开关+75槽，全样本） |
| E0093 | portfolio_backtest@1 | verdicted | inconclusive | E14 组合臂·52周新高×月正相位双重入场门（all_of，75槽，全样本） |
| E0094 | portfolio_backtest@1 | verdicted | inconclusive | E15 波动收紧臂·vol_target 0.10→0.08（月三态开关+75槽，全样本） |
| E0095 | portfolio_backtest@1 | verdicted | inconclusive | V1 子窗·2015-2018（股灾+熊市段）：冠军E10配置 |
| E0096 | portfolio_backtest@1 | verdicted | inconclusive | V2 子窗·2019-2021（结构牛段）：冠军E10配置 |
| E0097 | portfolio_backtest@1 | verdicted | inconclusive | V3 子窗·2022-2024（震荡下行段）：冠军E10配置 |
| E0098 | portfolio_backtest@1 | verdicted | inconclusive | V4 walk_forward 四折·冠军E10配置（2015-2024滚动样本外） |
