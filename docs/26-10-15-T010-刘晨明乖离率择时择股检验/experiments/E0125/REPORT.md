# E0125 portfolio_backtest@1

- 假设：logbias_zone骨架搬到ETF池（刘晨明原始用途=追踪主线行业/主题ETF的最近似复刻）：甜点区过滤+过热规避+负相位退出在ETF池2015-2024优于买入持有；B层显示行业ETF>15过热回调强确认(t=-2.2~-4.2)但甜点区 pooled 不显著，预期回撤治理有效、收益创造有限
- 评估模块：portfolio_backtest@1（attempt #101）
- 平台建议：inconclusive；最终判定：inconclusive
- 理由：ETF池臂Sharpe 0.325/年化0.60%/换手3.7，配对t=-0.63；甜点区日在ETF池稀疏导致准现金形态，牛市regime ΔSharpe-0.670，按建议确认inconclusive
- 警告：coverage_note(2015–2019 段仅长历史子集参与，约 1/7 池), fee_era_mismatch(早期段真实费率更高，成本被低估，结论按保守方向解读), survivorship_weighting(早期段只含活到今天的标的，偏差按段递增), survivorship_bias(universe 为当前池穿越历史), turnover_jump(换手增幅 +288%，成本可解释性须人工确认), bootstrap_band_crosses_zero(Sharpe 置信带跨零)

## 证据（完整明细见 report.json）

```json
{
  "base_summary": {
    "annual_return": 0.02519269331749663,
    "calmar": 0.055234700587902245,
    "max_drawdown": -0.4561026501339349,
    "sharpe": 0.22387274344556055,
    "sortino": 0.2821773032462133,
    "turnover": 0.8637219499478306
  },
  "degenerate_legs": [],
  "deltas_vs_base": {
    "delta_annual_return": -0.019210719073472937,
    "delta_calmar": 0.034572505429227414,
    "delta_max_drawdown": 0.38949358267354983,
    "delta_sharpe": 0.10115470836733728,
    "delta_sortino": 0.01341704186553988,
    "delta_turnover": 2.8792496663646485
  },
  "experiment_summary": {
    "annual_return": 0.005981974244023691,
    "calmar": 0.08980720601712966,
    "max_drawdown": -0.06660906746038509,
    "sharpe": 0.3250274518128978,
    "sortino": 0.2955943451117532,
    "turnover": 3.742971616312479
  },
  "fee_total": 1400.0,
  "is_compound": false,
  "mc_bands": {
    "acf1": 0.3676,
    "block": 5,
    "final_equity": {
      "high": 1027980.3710885885,
      "low": 899551.3875719929,
      "point": 963834.8155104006
    },
    "max_drawdown": {
      "high": -0.020075386886716857,
      "low": -0.10601160014963802,
      "point": -0.0769861161461981
    },
    "method": "circular_block",
    "n_boot": 1000
  },
  "pbo": null,
  "plateau": null,
  "regime_split": {
    "above": {
      "delta_annual_return": -0.2563222466697542,
      "delta_sharpe": -0.6703160983728111,
      "n_days": 1142,
      "sufficient_sample": true
    },
    "below": {
      "delta_annual_return": 0.1766694761152875,
      "delta_sharpe": 0.2552684879385566,
      "n_days": 1090,
      "sufficient_sample": true
    }
  },
  "stats": {
    "attempt_index": 101,
    "dsr": 0.0624384849712471,
    "dsr_gate_binding": false,
    "mintrl_days": 67921.5109305778,
    "paired": {
      "band": {
        "high": 0.02248389370213764,
        "low": -0.05345533116767572
      },
      "date_joined": true,
      "delta_sharpe_annual": -0.20446277125131437,
      "diff_sharpe_daily": -0.012879943931001534,
      "dsr_on_diff": 0.0007698340370932422,
      "n_pairs": 2430,
      "psr_on_diff": 0.2633670619185131,
      "t_stat": -0.6349172247370172
    },
    "psr": 0.6221215084309523,
    "psr_sortino": 0.5164702020062626,
    "sharpe_bootstrap": {
      "block": 49,
      "high": 0.9013753134228837,
      "low": -0.286842267951606,
      "n_boot": 1000,
      "point": 0.3250274518128978
    }
  },
  "trades": 280,
  "unfilled_by_reason": {
    "limit_down": 1
  },
  "window_mode": "static_holdout"
}
```