# E0121 event_study@1

- 假设：宽基ETF乖离率上穿进入甜点区[5,15]当日后，T+20前瞻收益显著高于无条件分布（描述层A：5只宽基T+20超额+1.5~+4.8pp）
- 评估模块：event_study@1（attempt #1）
- 平台建议：inconclusive；最终判定：inconclusive
- 理由：甜点区入场140事件T+20 Δ+1.77pp方向对但p=0.121未过5%门；T+40/60转为负(-0.25/-1.52pp)——短线效应真实但非长持信号，按建议确认inconclusive
- 警告：overlap_heavy(70% 事件前瞻窗口重叠), survivorship_bias(universe 为当前池穿越历史), coverage_note(2015–2019 段仅长历史子集参与，约 1/7 池), fee_era_mismatch(早期段真实费率更高，成本被低估，结论按保守方向解读), survivorship_weighting(早期段只含活到今天的标的，偏差按段递增), regime_unknown_days(400/2649，benchmark price gaps(2 日无收盘)), regime_warmup_unknown(201 日 SMA200 预热不足)

## 证据（完整明细见 report.json）

```json
{
  "clustering": {
    "bootstrap": "cluster_by_event_day",
    "design_effect": 2.105,
    "events_per_day": 1.373,
    "n_event_days": 102,
    "n_events": 140
  },
  "noise_band": {
    "high": 0.049900899286717454,
    "low": -0.007575913159465661
  },
  "p_value": 0.121,
  "path_stats": {},
  "per_horizon": {
    "10": {
      "baseline_mean": 0.0022936781954410747,
      "baseline_median": 0.0016369407807476088,
      "baseline_n": 11650,
      "baseline_win_rate": 0.5151072961373391,
      "delta_mean": 0.006992503593641371,
      "delta_win_rate": 0.08772958329528502,
      "event_mean": 0.009286181789082446,
      "event_median": 0.01084773001205308,
      "event_win_rate": 0.6028368794326241,
      "n_events": 141
    },
    "20": {
      "baseline_mean": 0.004572321517436761,
      "baseline_median": -0.00025145969905499,
      "baseline_n": 11600,
      "baseline_win_rate": 0.49732758620689654,
      "delta_mean": 0.017688175900863298,
      "delta_win_rate": 0.031243842364532037,
      "event_mean": 0.02226049741830006,
      "event_median": 0.009642395356660671,
      "event_win_rate": 0.5285714285714286,
      "n_events": 140
    },
    "40": {
      "baseline_mean": 0.009225714051068727,
      "baseline_median": -0.0015658512683116022,
      "baseline_n": 11500,
      "baseline_win_rate": 0.4916521739130435,
      "delta_mean": -0.002463258816591031,
      "delta_win_rate": -0.05902806043786618,
      "event_mean": 0.006762455234477696,
      "event_median": -0.024400684931506933,
      "event_win_rate": 0.4326241134751773,
      "n_events": 141
    },
    "5": {
      "baseline_mean": 0.0011640543174899845,
      "baseline_median": 0.0011600928074246841,
      "baseline_n": 11675,
      "baseline_win_rate": 0.5142612419700214,
      "delta_mean": 0.010740840005279185,
      "delta_win_rate": 0.0602068431363616,
      "event_mean": 0.01190489432276917,
      "event_median": 0.0065370432450553295,
      "event_win_rate": 0.574468085106383,
      "n_events": 141
    },
    "60": {
      "baseline_mean": 0.012625094009094513,
      "baseline_median": -0.00167632561788017,
      "baseline_n": 11400,
      "baseline_win_rate": 0.49201754385964913,
      "delta_mean": -0.015195221624534131,
      "delta_win_rate": -0.09485442329227323,
      "event_mean": -0.0025701276154396174,
      "event_median": -0.023985239852398532,
      "event_win_rate": 0.3971631205673759,
      "n_events": 141
    }
  },
  "primary_horizon": 20,
  "regime_split": {
    "above": {
      "baseline_kind": "regime_matched",
      "baseline_mean": 0.005925816858660308,
      "baseline_n": 5467,
      "delta_mean": 0.014320900842686704,
      "delta_mean_vs_global": 0.015674396183910252,
      "n_events": 73
    },
    "below": {
      "baseline_kind": "regime_matched",
      "baseline_mean": 0.007439556504321444,
      "baseline_n": 5331,
      "delta_mean": 0.052977847511245436,
      "delta_mean_vs_global": 0.055845082498130125,
      "n_events": 36
    }
  }
}
```