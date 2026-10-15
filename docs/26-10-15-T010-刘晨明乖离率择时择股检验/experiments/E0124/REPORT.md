# E0124 portfolio_backtest@1

- 假设：logbias_zone(甜点区5-15入/跌穿-5出)接入E0090防守骨架在全池2015-2024风险调整收益优于买入持有对照；描述层C显示个股甜点区无横截面溢价，故组合层效应若有应主要来自过热规避(>15不追)与负相位退出(<-5)的回撤治理
- 评估模块：portfolio_backtest@1（attempt #100）
- 平台建议：inconclusive；最终判定：inconclusive
- 理由：全池组合Sharpe 0.429 vs B&H 0.224但配对差序列t=-0.50(n=2430)未过1.645门；回撤-10.7%远浅于对照-45.6%、熊市regime ΔSharpe+0.387/牛市-0.343——防守型画像，方向性证据不足，按建议确认inconclusive
- 警告：coverage_note(2015–2019 段仅长历史子集参与，约 1/7 池), fee_era_mismatch(早期段真实费率更高，成本被低估，结论按保守方向解读), survivorship_weighting(早期段只含活到今天的标的，偏差按段递增), survivorship_bias(universe 为当前池穿越历史), turnover_jump(换手增幅 +1258%，成本可解释性须人工确认), bootstrap_band_crosses_zero(Sharpe 置信带跨零)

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
    "delta_annual_return": -0.008426489452280084,
    "delta_calmar": 0.1019843261549602,
    "delta_max_drawdown": 0.34946031674359856,
    "delta_sharpe": 0.2049920578800756,
    "delta_sortino": 0.3027447984785863,
    "delta_turnover": 12.576342868780541
  },
  "experiment_summary": {
    "annual_return": 0.016766203865216545,
    "calmar": 0.15721902674286245,
    "max_drawdown": -0.10664233339033635,
    "sharpe": 0.42886480132563615,
    "sortino": 0.5849221017247996,
    "turnover": 13.440064818728372
  },
  "fee_total": 9266.51951042305,
  "is_compound": false,
  "mc_bands": {
    "acf1": 0.1296,
    "block": 8,
    "final_equity": {
      "high": 1290014.8721942592,
      "low": 862309.7184466464,
      "point": 1071070.4827276105
    },
    "max_drawdown": {
      "high": -0.038476400931242966,
      "low": -0.18437021902941522,
      "point": -0.11604237265009232
    },
    "method": "circular_block",
    "n_boot": 1000
  },
  "pbo": null,
  "plateau": null,
  "regime_split": {
    "above": {
      "delta_annual_return": -0.22881424761170877,
      "delta_sharpe": -0.34281680993699326,
      "n_days": 1142,
      "sufficient_sample": true
    },
    "below": {
      "delta_annual_return": 0.1663514887816972,
      "delta_sharpe": 0.3865531691055186,
      "n_days": 1090,
      "sufficient_sample": true
    }
  },
  "stats": {
    "attempt_index": 100,
    "dsr": 0.11439329449813734,
    "dsr_gate_binding": false,
    "mintrl_days": 16332.772254475016,
    "paired": {
      "band": {
        "high": 0.023312797574224164,
        "low": -0.04703339087549996
      },
      "date_joined": true,
      "delta_sharpe_annual": -0.16109070622835958,
      "diff_sharpe_daily": -0.01014776064771436,
      "dsr_on_diff": 0.0012235152128868276,
      "n_pairs": 2430,
      "psr_on_diff": 0.30881475034757544,
      "t_stat": -0.5002341673424752
    },
    "psr": 0.737071597711607,
    "psr_sortino": 0.8252283371903196,
    "sharpe_bootstrap": {
      "block": 49,
      "high": 1.2148071517080459,
      "low": -0.34444188912634943,
      "n_boot": 1000,
      "point": 0.42886480132563615
    }
  },
  "trades": 1091,
  "unfilled_by_reason": {
    "below_min_order": 6,
    "limit_down": 58,
    "limit_up": 25,
    "lot_rounding": 25,
    "suspended": 2
  },
  "window_mode": "static_holdout"
}
```