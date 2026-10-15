# E0123 event_study@1

- 假设：宽基ETF乖离率跌穿-5%当日后，T+20前瞻收益显著低于无条件分布（刘晨明止损规则：大幅跌穿=主线终结）；若被拒绝则宽基上深穿更像超跌反弹而非终结——描述层A显示<-5桶T+20为+0.8~+4.7pp正收益，预期本实验将被拒绝
- 评估模块：event_study@1（attempt #2）
- 平台建议：inconclusive；最终判定：inconclusive
- 理由：跌穿-5%后T+20 Δ+0.34pp/T+60 Δ+1.25pp方向与'negative'假设相反(熊市regime Δ+2.73pp)——宽基上深穿是超跌反弹而非终结，止损规则不成立但检验未达显著，按建议确认inconclusive
- 警告：overlap_heavy(67% 事件前瞻窗口重叠), survivorship_bias(universe 为当前池穿越历史), coverage_note(2015–2019 段仅长历史子集参与，约 1/7 池), fee_era_mismatch(早期段真实费率更高，成本被低估，结论按保守方向解读), survivorship_weighting(早期段只含活到今天的标的，偏差按段递增), regime_unknown_days(400/2649，benchmark price gaps(2 日无收盘)), regime_warmup_unknown(201 日 SMA200 预热不足)

## 证据（完整明细见 report.json）

```json
{
  "clustering": {
    "bootstrap": "cluster_by_event_day",
    "design_effect": 4.243,
    "events_per_day": 1.679,
    "n_event_days": 112,
    "n_events": 188
  },
  "noise_band": {
    "high": 0.03370965091337486,
    "low": -0.01957013945855799
  },
  "p_value": 0.651,
  "path_stats": {},
  "per_horizon": {
    "10": {
      "baseline_mean": 0.0022936781954410747,
      "baseline_median": 0.0016369407807476088,
      "baseline_n": 11650,
      "baseline_win_rate": 0.5151072961373391,
      "delta_mean": -0.0004461668546091556,
      "delta_win_rate": 0.006169299607341805,
      "event_mean": 0.0018475113408319191,
      "event_median": 0.003884180790960423,
      "event_win_rate": 0.5212765957446809,
      "n_events": 188
    },
    "20": {
      "baseline_mean": 0.004572321517436761,
      "baseline_median": -0.00025145969905499,
      "baseline_n": 11600,
      "baseline_win_rate": 0.49732758620689654,
      "delta_mean": 0.0033849375465416776,
      "delta_win_rate": 0.06650220102714599,
      "event_mean": 0.007957259063978438,
      "event_median": 0.010532150051011047,
      "event_win_rate": 0.5638297872340425,
      "n_events": 188
    },
    "40": {
      "baseline_mean": 0.009225714051068727,
      "baseline_median": -0.0015658512683116022,
      "baseline_n": 11500,
      "baseline_win_rate": 0.4916521739130435,
      "delta_mean": 0.00431217086157259,
      "delta_win_rate": 0.08813506012950967,
      "event_mean": 0.013537884912641317,
      "event_median": 0.021617160695646676,
      "event_win_rate": 0.5797872340425532,
      "n_events": 188
    },
    "5": {
      "baseline_mean": 0.0011640543174899845,
      "baseline_median": 0.0011600928074246841,
      "baseline_n": 11675,
      "baseline_win_rate": 0.5142612419700214,
      "delta_mean": -0.003637217622492325,
      "delta_win_rate": 0.03361109845551047,
      "event_mean": -0.0024731633050023402,
      "event_median": 0.009037791043819965,
      "event_win_rate": 0.5478723404255319,
      "n_events": 188
    },
    "60": {
      "baseline_mean": 0.012625094009094513,
      "baseline_median": -0.00167632561788017,
      "baseline_n": 11400,
      "baseline_win_rate": 0.49201754385964913,
      "delta_mean": 0.012523676548626832,
      "delta_win_rate": 0.12500373273609555,
      "event_mean": 0.025148770557721346,
      "event_median": 0.025712783109548387,
      "event_win_rate": 0.6170212765957447,
      "n_events": 188
    }
  },
  "primary_horizon": 20,
  "regime_split": {
    "above": {
      "baseline_kind": "regime_matched",
      "baseline_mean": 0.005925816858660308,
      "baseline_n": 5467,
      "delta_mean": -0.0034903648726272063,
      "delta_mean_vs_global": -0.002136869531403659,
      "n_events": 34
    },
    "below": {
      "baseline_kind": "regime_matched",
      "baseline_mean": 0.007439556504321444,
      "baseline_n": 5331,
      "delta_mean": 0.027264757983926288,
      "delta_mean_vs_global": 0.030131992970810973,
      "n_events": 114
    }
  }
}
```