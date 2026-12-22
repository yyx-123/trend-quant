"""`head_to_head@1` 评估模块（决策 E5，详设 §6.1.2 形态预留 / §6.1.4 第三种形态）。

策略 A 与策略 B 直接对照（对照 = 另一策略版本，deltas 互算，不走
blank-base / benchmark 阶梯）。适用场景："两条策略线谁优"。

spec: {base: "strategyA@ver", ref: "strategyB@ver", window: [start, end]?}
"""

from __future__ import annotations

import json
import re

import numpy as np

from research.evaluations.base import EvaluationModule, register_evaluation

_VERSION_REF = re.compile(r"^[^@\s]+@[1-9]\d*$")


def _spec_errors(spec: dict, ctx: dict) -> list[str]:
    errors: list[str] = []
    if not isinstance(spec, dict):
        return ["spec must be a mapping"]
    base = str(spec.get("base") or "").strip()
    ref = str(spec.get("ref") or "").strip()
    for field, value in (("base", base), ("ref", ref)):
        if not value:
            errors.append(f"spec.{field} is required (strategy version ref)")
        elif not _VERSION_REF.match(value):
            errors.append(f"spec.{field} must be <id>@<version>, got {value!r}")
    if base and ref and base == ref:
        errors.append("spec.base and spec.ref must differ")
    if float(spec.get("initial_capital", 1_000_000)) != 1_000_000:
        errors.append("spec.initial_capital must be 1000000 for comparable performance grading")
    db = ctx.get("db")
    if db is not None and not errors:
        from portfolio.library import get_version

        for field, value in (("base", base), ("ref", ref)):
            if get_version(db, value) is None:
                errors.append(f"spec.{field} version not in library: {value}")
    return errors


def _subject_key(spec: dict) -> str:
    base = str((spec or {}).get("base") or "")
    ref = str((spec or {}).get("ref") or "")
    return "~".join(sorted([base, ref]))


def run_head_to_head(db, experiment: dict, ctx: dict) -> dict:
    from portfolio import service as portfolio_service
    from portfolio.library import require_version
    from portfolio.reports import daily_returns as _daily_returns
    from portfolio.seed import seed_default_library
    from portfolio.slots import REGISTRY, ensure_builtins
    from portfolio.strategy import parse_strategy_yaml
    from research import holdout
    from research.stats.bootstrap import _circular_blocks
    from research.stats.psr import moments as _moments
    from research.stats.psr import psr as _psr

    registry = (ctx or {}).get("registry") or REGISTRY
    market_db = (ctx or {}).get("market_db") or db
    ensure_builtins()
    seed_default_library(db, registry)

    spec = json.loads(experiment["spec_json"]) if isinstance(experiment["spec_json"], str) else experiment["spec_json"]
    a_ref, b_ref = str(spec["base"]), str(spec["ref"])

    windows = holdout.get_windows(db)
    window = spec.get("window") or [windows["sample_start"], windows["sample_end"]]
    start, end = str(window[0]), str(window[1])
    touched = holdout.check_window(
        db, start=start, end=end, experiment_id=experiment["id"],
        token_id=(ctx or {}).get("holdout_token"),
    )
    window_kind = "holdout" if touched else "sample"

    run_params = {
        "window": [start, end], "window_kind": window_kind,
        "initial_capital": float(spec.get("initial_capital", 1_000_000)),
    }
    cfg_a = parse_strategy_yaml(require_version(db, a_ref)["config_yaml"], registry)
    cfg_b = parse_strategy_yaml(require_version(db, b_ref)["config_yaml"], registry)
    result_a = portfolio_service.run_backtest(
        db, market_db=market_db, config=cfg_a, registry=registry, run_params=run_params, strategy_ref=a_ref,
    )
    result_b = portfolio_service.run_backtest(
        db, market_db=market_db, config=cfg_b, registry=registry, run_params=run_params, strategy_ref=b_ref,
    )
    runs_out = [
        {"engine_run_id": result_a["run_id"], "window_start": start, "window_end": end,
         "window_kind": window_kind, "holdout_touched": touched},
        {"engine_run_id": result_b["run_id"], "window_start": start, "window_end": end,
         "window_kind": window_kind, "holdout_touched": touched},
    ]

    rets_a = _daily_returns(result_a["daily_nav"]).dropna()
    rets_b = _daily_returns(result_b["daily_nav"]).dropna()
    joined = rets_a.to_frame("a").join(rets_b.to_frame("b"), how="inner").dropna()
    ra, rb = joined["a"].to_numpy(), joined["b"].to_numpy()

    mean_a, std_a, skew_a, kurt_a = _moments(ra)
    mean_b, std_b, _, _ = _moments(rb)
    sr_a = mean_a / std_a if std_a > 0 else 0.0
    sr_b = mean_b / std_b if std_b > 0 else 0.0

    # 配对日收益差：均值 / t 统计 / 区块 bootstrap ΔSharpe 置信带
    diff = ra - rb
    t_stat = float(diff.mean() / diff.std(ddof=1) * np.sqrt(len(diff))) if len(diff) > 1 and diff.std(ddof=1) > 0 else 0.0
    rng = np.random.default_rng(7)
    d_sharpes = []
    n = len(joined)
    if n >= 30:
        block = max(2, round(np.sqrt(n)))
        for _ in range(500):
            idx = _circular_blocks(n, block, rng)
            sa, sb = ra[idx], rb[idx]
            std_sa, std_sb = sa.std(ddof=1), sb.std(ddof=1)
            if std_sa > 0 and std_sb > 0:
                d_sharpes.append(float(sa.mean() / std_sa - sb.mean() / std_sb))
    d_band = (
        {"low": float(np.percentile(d_sharpes, 2.5)),
         "high": float(np.percentile(d_sharpes, 97.5))}
        if len(d_sharpes) >= 50 else None
    )
    psr_ab = _psr(sr_a, sr_b, len(ra), skew_a, kurt_a)

    # R23A-F1（P1）：判定门必须用**配对**口径。h2h 比较的两条腿同窗同池（天然高相关
    # 配对），此前却拿"单序列 PSR + 基准已实现 Sharpe 当常数"当 AND 门——平台在
    # `verdict_rules` 里已明确那是口径错误（DS-P1-6），backtest 已改配对门，h2h 漏改。
    # 实测（n=2430、ρ=0.98、真 ΔSR=0.3）：配对 t 命中 99.9%，而该 PSR 门命中 0.0%
    # → `confirmed` 在高相关场景恒不可达（一律落 insufficient-evidence）。
    # 这里复用与 backtest 完全相同的配对统计（同一函数、同一 n_trials 语义），
    # 判定阈值也走 verdict_rules 的单一真源。
    from research.stats.paired import paired_sharpe_comparison
    from research.verdict_rules import dsr_gate_binding, load_rules, paired_gate_ok

    paired_stats = paired_sharpe_comparison(
        ra, rb, n_trials=max(int(experiment.get("attempt_index") or 1), 1)
    ) if len(ra) >= 30 else None
    _rules = load_rules(db)

    from research.evaluations._common import long_window_annotations
    from rule_backtest.metrics import compute_summary

    # 换手不得报假 0（DS-P1-3 同类残留）——两条腿都落了 engine_runs，
    # 按 fills 实算成交总额。
    def _real_turnover(result: dict) -> float:
        fills = (
            portfolio_service.load_fills(db, result["run_id"])
            if result.get("run_id") else []
        )
        return sum(float(f["quantity"]) * float(f["fill_price"]) for f in fills)

    summary_a = compute_summary(result_a["daily_nav"], trades=[], turnover_total=_real_turnover(result_a))
    summary_b = compute_summary(result_b["daily_nav"], trades=[], turnover_total=_real_turnover(result_b))

    # 与 backtest 路径同口径——**任一腿退化**（零成交/全现金，
    # 日收益只有计息浮点残差）时 Sharpe 是噪声（实测 ≈6e12），作差会把正常腿判成
    # rejected。这里同样判定退化并显式标注，绝不让噪声决定判定。
    _degenerate_legs = []
    # （第 6 次复发）：必须走"NAV + Sharpe"两条腿——只传 NAV 时，**合法可配置**
    # 的极小仓位腿（weights/risk_budget_pct 下限可达 1e-4 量级 → |sharpe| 85~287）
    # 会被判"未退化"，其噪声直接翻转判定（实测 confirmed/rejected 双向翻转）
    from rule_backtest.metrics import is_degenerate_summary

    for _name, _summary in (("a", summary_a), ("b", summary_b)):
        _rows = result_a["daily_nav"] if _name == "a" else result_b["daily_nav"]
        if is_degenerate_summary(_rows, _summary):
            _degenerate_legs.append(_name)
    _degenerate = bool(_degenerate_legs)
    if _degenerate:
        # 退化腿的噪声必须**在组装 evidence/report 之前**
        # 清掉——此前只把局部 `d_band` 置 None，而 evidence["paired"] 里已经拷进去
        # 的那份噪声置信带与 summary_a/summary_b 的 6.1e12 Sharpe 仍会被持久化。
        d_band = None
        psr_ab = None
        for _summary in (summary_a, summary_b):
            _summary["sharpe"] = None
            _summary["sortino"] = None
            _summary["degenerate_leg"] = True

    def _d(key: str, a_val, b_val):
        if _degenerate and key in ("delta_sharpe", "delta_sortino"):
            return None
        if a_val is None or b_val is None:
            return None
        return float(a_val - b_val)

    evidence = {
        "dsr_gate_binding": dsr_gate_binding(_rules),
        "deltas": {
            "delta_annual_return": _d("delta_annual_return",
                                     summary_a["annual_return"], summary_b["annual_return"]),
            "delta_sharpe": _d("delta_sharpe", summary_a["sharpe"], summary_b["sharpe"]),
            "delta_max_drawdown": _d("delta_max_drawdown",
                                    summary_a["max_drawdown"], summary_b["max_drawdown"]),
        },
        "degenerate_legs": _degenerate_legs,
        "paired": {
            "n_days": len(joined),
            "mean_daily_diff": float(diff.mean()) if len(diff) else None,
            "t_stat": t_stat,
            "delta_sharpe_band": d_band,
            "psr_a_over_b": psr_ab,
            # R23A-F1：配对显著性（判定真源）——单调件 PSR/DSR 只作展示
            "dsr_on_diff": None if paired_stats is None else paired_stats.get("dsr_on_diff"),
            "delta_sharpe_annual": None if paired_stats is None else paired_stats.get("delta_sharpe_annual"),
            "n_pairs": None if paired_stats is None else paired_stats.get("n_pairs"),
            "gate": "paired",
        },
    }
    from research.performance import (
        performance_grade, position_count_series, position_count_stats,
    )

    positions_a = portfolio_service.load_positions(db, result_a["run_id"])
    positions_b = portfolio_service.load_positions(db, result_b["run_id"])
    counts_a = position_count_series(positions_a, result_a["daily_nav"])
    counts_b = position_count_series(positions_b, result_b["daily_nav"])
    evidence.update({
        "performance_grade_a": performance_grade(summary_a, counts_a, "head_to_head@1"),
        "performance_grade_b": performance_grade(summary_b, counts_b, "head_to_head@1"),
        "position_count_series_a": counts_a,
        "position_count_series_b": counts_b,
        "actual_positions_a": position_count_stats(counts_a),
        "actual_positions_b": position_count_stats(counts_b),
        "average_exposure_a": float(np.mean([r.get("exposure", 0.0) for r in result_a["daily_nav"]])),
        "average_exposure_b": float(np.mean([r.get("exposure", 0.0) for r in result_b["daily_nav"]])),
    })
    warnings = [
        "survivorship_bias(universe 为当前池穿越历史)",
        # 长窗口三注记（§6.6.4 对全部评估模块生效，此前漏接）
        *long_window_annotations(start),
    ]
    if touched:
        warnings.append("holdout_touched")

    suggested = "inconclusive"
    if _degenerate:
        # 退化腿（零成交/全现金）时 ΔSharpe/置信带/PSR 全是噪声 →
        # **不判定**，并如实告警（此前会把正常腿判成 rejected）
        warnings.append(
            "degenerate_leg(" + "/".join(_degenerate_legs)
            + " 腿的 Sharpe/置信带/PSR 不可用（零成交/全现金、近零方差或极短窗口等）："
            "已记 None，判定按 inconclusive)"
        )
    elif d_band is not None and len(joined) >= 30:
        # 配对门（R23A-F1 引入、R24A-F3 与 backtest 统一到 `paired_gate_ok`）：
        # 显著性 = 配对 t ≥ max(min_t_stat, t_crit(n−1)) **且**差序列
        # DSR > min_dsr_on_diff（注意：缺省 min_dsr_on_diff=0 时该腿恒真，
        # evidence.dsr_gate_binding=False 如实标注"没有多重检验折扣"）。
        # 区块 bootstrap 置信带（delta_sharpe_band）**只是展示证据、不当门**：
        # 此前 h2h 额外要求"带整段不含 0"（≈单尾 2.5%），于是同一份配对证据在
        # h2h 与 backtest 下可得出相反判定（合成 AR(1) ρ=0.3、t≈1.9 时
        # backtest 门过而带含 0 的比例 99%）。门的等效 α 一并落库。
        paired_ok = paired_gate_ok(paired_stats, rules=_rules)
        evidence["gate_alpha"] = 0.05
        evidence["gate"] = "paired_t_one_sided_5pct"
        if paired_ok:
            suggested = "confirmed"   # A 显著优于 B
        elif paired_gate_ok(paired_stats, rules=_rules, direction="negative"):
            suggested = "rejected"    # A 显著劣于 B（对称的配对显著性）

    report = {
        "spec": spec, "window": [start, end],
        "engine_runs": [r["engine_run_id"] for r in runs_out],
        "summary_a": {k: summary_a[k] for k in ("annual_return", "max_drawdown", "sharpe", "sortino")},
        "summary_b": {k: summary_b[k] for k in ("annual_return", "max_drawdown", "sharpe", "sortino")},
        "evidence": evidence, "warnings": warnings,
    }
    return {
        "baseline": {"kind": "strategy", "ref": b_ref,
                     "summary": {k: summary_b[k] for k in ("annual_return", "max_drawdown", "sharpe")}},
        "evidence": evidence,
        "warnings": warnings,
        "report": report,
        "suggested_verdict": suggested,
        "runs": runs_out,
    }


def build_module() -> EvaluationModule:
    return EvaluationModule(
        name="head_to_head", version=1,
        description="策略 A vs 策略 B 直接对照（对照=另一策略版本）",
        validate_spec=_spec_errors,
        subject_key=_subject_key,
        runner=run_head_to_head,
    )


register_evaluation(build_module())
