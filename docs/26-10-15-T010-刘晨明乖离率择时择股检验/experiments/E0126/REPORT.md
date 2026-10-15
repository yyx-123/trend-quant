# E0126 event_study@1

- 假设：行业ETF乖离率上穿进入甜点区[5,15]后T+20显著高于无条件（刘晨明核心用途=追踪主线行业；B层 pooled 日截面 t=0.89 不显著，本实验给正式事件层检验）
- 评估模块：event_study@1（attempt #3）
- 平台建议：inconclusive；最终判定：inconclusive
- 理由：行业ETF甜点区1859事件T+20 Δ+0.72pp但p=0.292，h≥40转负——pooled去幸存者偏差后甜点区效应弱，按建议确认inconclusive
- 警告：overlap_heavy(73% 事件前瞻窗口重叠), survivorship_bias(universe 为当前池穿越历史), coverage_note(2015–2019 段仅长历史子集参与，约 1/7 池), fee_era_mismatch(早期段真实费率更高，成本被低估，结论按保守方向解读), survivorship_weighting(早期段只含活到今天的标的，偏差按段递增), regime_unavailable(benchmark 510500.SS not in eval panel——regime 分段/塌陷否决/single_regime 注记全部缺席), regime_warmup_unknown(2431 日 SMA200 预热不足)

## 证据（完整明细见 report.json）

```json
{
  "clustering": {
    "bootstrap": "cluster_by_event_day",
    "design_effect": 22.49,
    "events_per_day": 3.043,
    "n_event_days": 611,
    "n_events": 1859
  },
  "noise_band": {
    "high": 0.03280545538996081,
    "low": -0.00901423977653108
  },
  "p_value": 0.292,
  "path_stats": {},
  "per_horizon": {
    "10": {
      "baseline_mean": 0.002093814214914462,
      "baseline_median": -0.002154011847065207,
      "baseline_n": 93649,
      "baseline_win_rate": 0.4780296639579707,
      "delta_mean": 0.009163518139180074,
      "delta_win_rate": 0.052077862923749774,
      "event_mean": 0.011257332354094537,
      "event_median": 0.004908688838834663,
      "event_win_rate": 0.5301075268817205,
      "n_events": 1860
    },
    "20": {
      "baseline_mean": 0.004410743087471374,
      "baseline_median": -0.004767580452920139,
      "baseline_n": 92679,
      "baseline_win_rate": 0.46959936986803913,
      "delta_mean": 0.0072079495971406945,
      "delta_win_rate": 0.01883527241275701,
      "event_mean": 0.011618692684612068,
      "event_median": -0.002194586686174005,
      "event_win_rate": 0.48843464228079614,
      "n_events": 1859
    },
    "40": {
      "baseline_mean": 0.009306539041668815,
      "baseline_median": -0.006571741511500528,
      "baseline_n": 90741,
      "baseline_win_rate": 0.47139661233620966,
      "delta_mean": -0.0013873587967881493,
      "delta_win_rate": -0.04236435427169355,
      "event_mean": 0.007919180244880666,
      "event_median": -0.01945849191611898,
      "event_win_rate": 0.4290322580645161,
      "n_events": 1860
    },
    "5": {
      "baseline_mean": 0.0010741813572663031,
      "baseline_median": -0.0014059753954306364,
      "baseline_n": 94135,
      "baseline_win_rate": 0.47625219100228394,
      "delta_mean": 0.010201055734369562,
      "delta_win_rate": 0.02482307781492038,
      "event_mean": 0.011275237091635866,
      "event_median": 0.0008864910543920912,
      "event_win_rate": 0.5010752688172043,
      "n_events": 1860
    },
    "60": {
      "baseline_mean": 0.012683280349169457,
      "baseline_median": -0.009581881533100911,
      "baseline_n": 88841,
      "baseline_win_rate": 0.4677795162143605,
      "delta_mean": -0.002155464613231536,
      "delta_win_rate": -0.025306397934790614,
      "event_mean": 0.010527815735937921,
      "event_median": -0.01972407902426543,
      "event_win_rate": 0.44247311827956987,
      "n_events": 1860
    }
  },
  "primary_horizon": 20,
  "regime_split": {}
}
```