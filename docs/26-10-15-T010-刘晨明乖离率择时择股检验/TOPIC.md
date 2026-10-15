# T010 刘晨明乖离率LOGBIAS20复刻——宽基择时与横截面择股检验

- 状态：concluded
- 问题：广发刘晨明乖离率（减法版：(lnC-EMA20(lnC))×100）的甜点区/止损规则在本平台数据上是否可复现其价值？(a)择时层：宽基ETF 2015-2024 各偏离度分组（<-5/-5~0/0~5/5~15/>15）的T+5/10/20/40/60前瞻收益是否呈'5~15甜点区最优、>15过热回调、<-5深穿续跌'形态；事件层'进入甜点区'前瞻为正、'跌穿-5%'前瞻为负；(b)择股层：全池横截面乖离率分桶是否有排序力/甜点形态；组合层 logbias_zone 信号接入防守骨架是否优于买入持有对照。
- 创建：2026-10-15 19:55:57（ai-cli-070dd98d615b）
- 结论分级：insufficient-evidence
- 结论：【课题回答】刘晨明乖离率（减法版 (lnC-EMA20(lnC))×100）规则体系在本池 2015-2024 的检验呈'入场侧半确认、止损侧证伪、择股侧无溢价'：(a)【择时·甜点区入场：方向真实但不显著】宽基ETF上穿进入[5,15%]甜点区（logbias_zone@1，45c4b55）140事件 T+5/T+10/T+20 Δ=+1.07/+0.70/+1.77pp（E0121，p=0.121 inconclusive）；行业ETF池 1859事件 T+20 Δ+0.72pp（E0126，p=0.292）；h≥40 一致衰减转负——是短线交易信号而非配置信号。(b)【择时·过热规避：强确认（描述层）】行业ETF池 >15% 桶 T+5 Δ-2.48pp(t=-3.03)/T+10 -3.52(t=-4.01)/T+60 -7.68(t=-4.21)；创业板 >15 后 T+40 -17.3pp(胜率18%，n=11)——'不追过热'是全套规则中证据最强的一条。(c)【择时·跌穿-5%止损：证伪】宽基 188事件 T+20 Δ+0.34pp/T+60 +1.25pp（熊市regime +2.73pp，E0123 expect negative 方向相反 p=0.651）；行业ETF 2112事件 T+20 +0.22/T+60 +0.99pp（E0127 同反向）——pooled 口径下深穿更多是超跌反弹而非主线终结；刘晨明原文统计对象为后验主线（自述幸存者偏差），去幸存者后止损规则不成立，若机械执行会系统性卖在反弹前。(d)【择股：甜点区无横截面溢价】全池个股（672只+流动性1e8，日截面配对t）[5,15]桶 T+5 Δ-0.10pp(t=-2.07)/T+20 -0.16pp(t=-1.76)，[-5,0)/[0,5)桶一致负(t至-6.9)；仅 <-5 短期反弹(T+20 +0.21 t=2.29)与 >15 短期弱负(T+10 -0.26 t=-1.28)两个反转端点有效——个股层面乖离率更像短期反转因子而非动量甜点，不建议作选股排序因子。(e)【组合层：防守画像，未过显著门】logbias_zone 接入 E0090 防守骨架（全池 75槽+vol_target10/60+月度缓冲轮换+252动量）：年化1.68%/Sharpe 0.429/MDD -10.7%（对照B&H 0.224/-45.6%），配对差序列 t=-0.50（E0124 inconclusive）；ETF池臂 Sharpe 0.325/年化0.60% 准现金形态（E0125，t=-0.63）。regime 分裂沿 T004/T005 规律：熊市减亏(ΔSharpe+0.39)牛市少赚(-0.34)，防守形态 Sharpe 上限~0.5 的三家族证据（T005/T006）再加一例。【对实践的建议】乖离率指标在本池的正确用法=短线择时辅助（甜点区入场T+5~20、>15%不追），不适合：<-5%机械止损（宽基/行业池反向）、个股截面选股（无溢价）、低频配置信号（h≥40衰减）。【诚实声明】6实验全部 inconclusive、0 confirmed、0 rejected、无晋升（logbias_zone@1 不构成库内策略线）；描述层（B/C层日截面配对t）未做多重检验校正、仅为形态证据；阈值5/15/-5取自原文未拟合（除法版经ln量级换算与减法版一致）；模块exit为单日穿越语义、entry为状态语义；全部实验样本窗2015-2024、holdout 2025+未触碰（描述层数据只加载至2024-12-31）；宽基>15桶样本极小（n=2~11）已标注；事件层名义p偏乐观（§5.4）未当强证据；早期覆盖率与幸存者偏差注记见各报告 warnings。

## 平台量化摘要（决策 20）

```json
{
  "effect_sizes": {
    "by_module": {
      "event_study": {
        "median": 0.005296443571841186,
        "n": 4
      },
      "portfolio_backtest": {
        "median": 0.15307338312370644,
        "n": 2
      }
    },
    "direction_consistency": 0.6666666666666666,
    "median": 0.012448062749001995,
    "n": 6,
    "note": "方向一致率 = 与假设（spec.expect）同向的占比（§6.4.2）；median 为跨族混合口径，分族中位数（by_module）才可解释"
  },
  "fdr": {
    "n_excluded": 1,
    "n_tested": 6,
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
    "inconclusive": 6,
    "no_verdict": 1
  },
  "warnings_aggregated": {
    "bootstrap_band_crosses_zero": 2,
    "coverage_note": 6,
    "fee_era_mismatch": 6,
    "overlap_heavy": 4,
    "regime_unavailable": 2,
    "regime_unknown_days": 2,
    "regime_warmup_unknown": 4,
    "survivorship_bias": 6,
    "survivorship_weighting": 6,
    "turnover_jump": 2
  }
}
```

## 实验清单

| 实验 | 评估模块 | 状态 | verdict | 标题 |
|---|---|---|---|---|
| E0121 | event_study@1 | verdicted | inconclusive | event_study@1 |
| E0122 | event_study@1 | rejected_intake |  | event_study@1 |
| E0123 | event_study@1 | verdicted | inconclusive | event_study@1 |
| E0124 | portfolio_backtest@1 | verdicted | inconclusive | portfolio_backtest@1 |
| E0125 | portfolio_backtest@1 | verdicted | inconclusive | portfolio_backtest@1 |
| E0126 | event_study@1 | verdicted | inconclusive | event_study@1 |
| E0127 | event_study@1 | verdicted | inconclusive | event_study@1 |
