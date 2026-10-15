# E0127 event_study@1

- 假设：行业ETF乖离率跌穿-5%后T+20显著低于无条件（刘晨明止损规则在其原始对象上的检验；B层显示<-5桶T+20 +0.63pp t=3.88 为反弹，预期被拒绝）
- 评估模块：event_study@1（attempt #4）
- 平台建议：inconclusive；最终判定：inconclusive
- 理由：行业ETF跌穿-5%后T+20 Δ+0.22pp/T+60 +0.99pp方向与negative假设相反，止损规则在行业ETF池同样不成立(反弹非终结)，按建议确认inconclusive
- 警告：overlap_heavy(76% 事件前瞻窗口重叠), survivorship_bias(universe 为当前池穿越历史), coverage_note(2015–2019 段仅长历史子集参与，约 1/7 池), fee_era_mismatch(早期段真实费率更高，成本被低估，结论按保守方向解读), survivorship_weighting(早期段只含活到今天的标的，偏差按段递增), regime_unavailable(benchmark 510500.SS not in eval panel——regime 分段/塌陷否决/single_regime 注记全部缺席), regime_warmup_unknown(2431 日 SMA200 预热不足)

## 证据（完整明细见 report.json）

```json
{
  "clustering": {
    "bootstrap": "cluster_by_event_day",
    "design_effect": 22.695,
    "events_per_day": 4.571,
    "n_event_days": 462,
    "n_events": 2112
  },
  "noise_band": {
    "high": 0.024386647691229252,
    "low": -0.010823093567689374
  },
  "p_value": 0.626,
  "path_stats": {},
  "per_horizon": {
    "10": {
      "baseline_mean": 0.002093814214914462,
      "baseline_median": -0.002154011847065207,
      "baseline_n": 93649,
      "baseline_win_rate": 0.4780296639579707,
      "delta_mean": -1.4616094308574686e-05,
      "delta_win_rate": 0.01841751747263093,
      "event_mean": 0.0020791981206058872,
      "event_median": 0.0,
      "event_win_rate": 0.4964471814306016,
      "n_events": 2111
    },
    "20": {
      "baseline_mean": 0.004410743087471374,
      "baseline_median": -0.004767580452920139,
      "baseline_n": 92679,
      "baseline_win_rate": 0.46959936986803913,
      "delta_mean": 0.0022407731470703365,
      "delta_win_rate": 0.0408172967986275,
      "event_mean": 0.00665151623454171,
      "event_median": 0.0021704517083327435,
      "event_win_rate": 0.5104166666666666,
      "n_events": 2112
    },
    "40": {
      "baseline_mean": 0.009306539041668815,
      "baseline_median": -0.006571741511500528,
      "baseline_n": 90741,
      "baseline_win_rate": 0.47139661233620966,
      "delta_mean": 0.004805387859587288,
      "delta_win_rate": 0.012734131387144187,
      "event_mean": 0.014111926901256103,
      "event_median": -0.0022022022022022414,
      "event_win_rate": 0.48413074372335385,
      "n_events": 2111
    },
    "5": {
      "baseline_mean": 0.0010741813572663031,
      "baseline_median": -0.0014059753954306364,
      "baseline_n": 94135,
      "baseline_win_rate": 0.47625219100228394,
      "delta_mean": -0.0014702796568295971,
      "delta_win_rate": 0.04482786584281312,
      "event_mean": -0.00039609829956329393,
      "event_median": 0.002564102564102555,
      "event_win_rate": 0.5210800568450971,
      "n_events": 2111
    },
    "60": {
      "baseline_mean": 0.012683280349169457,
      "baseline_median": -0.009581881533100911,
      "baseline_n": 88841,
      "baseline_win_rate": 0.4677795162143605,
      "delta_mean": 0.009912354154398914,
      "delta_win_rate": 0.031509920071759845,
      "event_mean": 0.02259563450356837,
      "event_median": 0.0,
      "event_win_rate": 0.4992894362861203,
      "n_events": 2111
    }
  },
  "primary_horizon": 20,
  "regime_split": {}
}
```