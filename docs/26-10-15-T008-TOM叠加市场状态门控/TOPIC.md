# T008 TOM叠加市场状态门控——非牛市才开TOM与其随机4日消融（T007后续）

- 状态：concluded
- 问题：T007已证TOM效应存在但2025+强牛段失效（三只宽基ETF全负、劣于随机4日位置）。若用先验市场状态门（不做样本内调参：自身SMA200上下方、trend_score≤+5、滚动月趋势m_trend≤+9）识别非牛市（熊市/震荡），仅在非牛市执行TOM：(1)TOM租金是否集中于弱势段（事件层下方段Δ是否强于上方段）？(2)门控后策略的风险调整收益（Sharpe/MDD）是否优于无门控TOM与买入持有？(3)同门控下随机连续4日消融是否仍显著劣于TOM位置？(4)门控能否消除2025+强牛段的绝对亏损（含'非牛TOM+牛市持有'组合变体）？
- 创建：2026-10-15 14:40:26（ai-cli-8fd1b7327f96）
- 结论分级：mixed
- 结论：【课题回答】'识别非牛市才开TOM'的门控假设在样本窗被证伪一半：门控不能让TOM变得更强，它的真实价值只有2025+强牛段的少亏。【事件层（6实验，样本窗2015-2024，门=自身SMA200无调参）】TOM租金并不集中于弱势段——512100/159915的上方段4日前瞻收益Δ=+1.303%/+1.651%（confirmed，p=0.017/0.016）反而强于下方段（+0.490%/+0.733%，inconclusive）；510300弱势段略强（+0.643% vs +0.444%）但两组均inconclusive。两组Δ之差=事件均值之差（全域基线相消），结论干净：2025+的TOM失效不是'牛市无租金'的结构规律，更像效应近端衰减。【NAV层（3门×3标的，门先验无拟合：510300 SMA200下方/自身ts≤+5/自身mt≤+9）】全样本门控不提升风险调整收益：Sharpe变化-0.15~+0.12（159915 G_ts 0.90→1.02、512100 G_mt 0.73→0.80为仅有实质改善），绝对收益一律下降（例外：512100 G_mt 8.61→9.03%）——提升主要来自敞口收缩的波动分母效应。机制分组显示租金集中于ts震荡+弱熊桶（159915：1.32%/1.35% vs 强牛0.83%），但SMA200二分上下方接近、多数桶t<2，不足以支撑'避开强牛'规则。【hold25（2025-01~2026-09，用户指定窗口授权）】门控的真实考场：G_mkt把三只TOM亏损修成≈0（+0.66/+4.16/+3.14%，门仅放行9.5%窗口）；G_mt三只转正（+1.76/+11.65/+6.37%，512100 Sharpe 1.30为17结构小样本观察仅记录）；G_ts仍弱。同门随机消融：全样本各门TOM Sharpe分位98.4~100%（p≤0.016）——门控不制造伪位置alpha；5y/hold25段TOM≈随机，近端效应弱不因门控改变。【COMBO失败】'强牛持有B&H+非牛TOM'的日线ts切换版在hold25把510300的B&H +10.46%做成-4.76%、159915 +31.28%做成-8.07%——日线趋势开关V型反弹踏空+whipsaw磨损（T004机制归因①同款），组合版若要做须用更钝的月维度状态机，留待后续课题。【诚实声明】6实验4 inconclusive+2 confirmed、0 rejected，无晋升；G_ts_inv（仅强牛）整族为事后诊断（选择偏差）不参与建议；门NaN预热期放行（512100 m_trend预热约2年）已标注；hold25为一次性披露未用于门参数选择；事件层confirmed=含信息级（SKILL §5.4）。

## 平台量化摘要（决策 20）

```json
{
  "effect_sizes": {
    "by_module": {
      "event_study": {
        "median": 0.006878916086317926,
        "n": 6
      }
    },
    "direction_consistency": 1.0,
    "median": 0.006878916086317926,
    "n": 6,
    "note": "方向一致率 = 与假设（spec.expect）同向的占比（§6.4.2）；median 为跨族混合口径，分族中位数（by_module）才可解释"
  },
  "fdr": {
    "n_excluded": 0,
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
  "suggested_grade": "supported",
  "verdict_counts": {
    "confirmed": 2,
    "inconclusive": 4
  },
  "warnings_aggregated": {
    "context_filter_warmup_excluded": 2,
    "coverage_note": 6,
    "fee_era_mismatch": 6,
    "regime_unavailable": 6,
    "regime_warmup_unknown": 6,
    "survivorship_bias": 6,
    "survivorship_weighting": 6
  }
}
```

## 实验清单

| 实验 | 评估模块 | 状态 | verdict | 标题 |
|---|---|---|---|---|
| E0115 | event_study@1 | verdicted | inconclusive | E-TOM弱势段-510300.SS |
| E0116 | event_study@1 | verdicted | inconclusive | E-TOM弱势段-512100.SS |
| E0117 | event_study@1 | verdicted | inconclusive | E-TOM弱势段-159915.SZ |
| E0118 | event_study@1 | verdicted | inconclusive | E-TOM强势段-510300.SS |
| E0119 | event_study@1 | verdicted | confirmed | E-TOM强势段-512100.SS |
| E0120 | event_study@1 | verdicted | confirmed | E-TOM强势段-159915.SZ |
