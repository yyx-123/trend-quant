"""课题结论的量化纪律（决策 20，详设 §6.4.2）。

课题结论不允许是纯叙事（挑樱桃风险）。平台在课题 concluded 前自动生成
量化摘要，结论必须建立在它之上：
- verdict 计数（含失败，一个不许藏）；
- 效应量汇总：各子实验 Δ主指标的中位数与方向一致率；
- 家族错误校正：课题内全部实验按 BH/FDR 重新校正，报告校正后仍显著的比例；
- 警告聚合：各子实验 warnings 的并集与频次。

**明确不做**：不把多个实验的 p 值合并成一个"总检验"（Fisher 合并等）——
子实验共享数据与基准，独立性假设不成立，合并 p 值是统计学装饰。
"""

from __future__ import annotations

from collections import Counter

from research.ledger import loads
from research.stats.fdr_pbo import bh_fdr

# 结论分级（平台给建议，作者可降不可升）
GRADE_STRENGTH = {"supported": 2, "refuted": 2, "mixed": 1, "insufficient-evidence": 0}


def _effect_size(verdict_row: dict) -> float | None:
    """各模块的 Δ主指标（backtest: ΔSharpe；event: 主 horizon delta_mean；
    bucket: q_spread；distribution: 无效应量）。"""
    evidence = loads(verdict_row.get("evidence_json"), {})
    if "deltas_vs_base" in evidence:
        return evidence["deltas_vs_base"].get("delta_sharpe")
    if "per_horizon" in evidence:
        h = str(evidence.get("primary_horizon", ""))
        return (evidence["per_horizon"].get(h) or {}).get("delta_mean")
    if "q_spread" in evidence:
        return evidence.get("q_spread")
    return None


def build_conclusion_summary(db, topic_id: str) -> dict:
    """平台量化摘要（concluded 前置条件）。"""
    with db.connect() as conn:
        exps = conn.execute(
            """SELECT id, evaluation_module, status, spec_json, is_reproduction
               FROM research_experiments
               WHERE topic_id = ? ORDER BY id""",
            (topic_id,),
        ).fetchall()
        verdicts = conn.execute(
            """SELECT v.* FROM research_verdicts v
               JOIN research_experiments e ON e.id = v.experiment_id
               WHERE e.topic_id = ? AND v.final_verdict IS NOT NULL
               ORDER BY v.experiment_id, v.id""",
            (topic_id,),
        ).fetchall()

    # 每个实验取定论 verdict——定论语义（GLM53F-P1-4）：supersedes IS NULL
    # 的原生/确认链优先于复核稿（复核 verdict 带 supersedes 指针且由平台自动
    # 落定 final=suggested，若按 id 后写覆盖，未经人审的复核稿可翻转课题
    # 分级），与 verdict.latest_verdict 同语义；复核稿只经 supersedes 反查可见
    latest: dict[str, dict] = {}
    for v in verdicts:
        exp_id = v["experiment_id"]
        prev = latest.get(exp_id)
        if prev is None:
            latest[exp_id] = dict(v)
        elif prev["supersedes"] is not None and v["supersedes"] is None:
            latest[exp_id] = dict(v)  # 原生定论覆盖复核稿
        elif (prev["supersedes"] is None) == (v["supersedes"] is None) and v["id"] > prev["id"]:
            latest[exp_id] = dict(v)  # 同类链内取新

    counts = Counter()
    effects: list[float] = []
    effects_by_module: dict[str, list[float]] = {}
    warnings_counter: Counter = Counter()
    pvals: list[float] = []
    excluded = 0   # 未产出可比 p 的实验数（R23A-F4）
    dir_hits = 0
    dir_total = 0
    performance_grades: list[str] = []
    # 复现（is_reproduction=1）**不进家族**（T001 核查 N8 收口）：N8 放开"已关
    # 课题可 rerun"时的安全论证是"复现行只更新审计面、结论面不动"，但本摘要此前
    # 没有复现过滤——T001 在今天复算会因 E0011（rejected）把建议分级从
    # insufficient-evidence 翻成 refuted（家族 m 8→10），与冻结摘要互相矛盾。
    # 复现与原件是**同一份 spec**，计入家族等于同一份证据被数两次（尝试计数/
    # DSR 早已排除复现，这里与之对齐）。复现单列于 reproductions 供审计。
    main_exps = [e for e in exps if not int(e["is_reproduction"] or 0)]
    repro_exps = [e for e in exps if int(e["is_reproduction"] or 0)]
    for exp in main_exps:
        v = latest.get(exp["id"])
        if v is None:
            counts["no_verdict"] += 1
            # R24B-F10：无 verdict 的实验（工程失败等）同样**不出可比 p**，
            # 必须计入 n_excluded —— 否则 `n_tested < 课题实验数` 无法解释，
            # 正是 R23A-F4 要消灭的"家族 m 少计而不可见"。
            excluded += 1
            continue
        counts[v["final_verdict"]] += 1
        effect = _effect_size(v)
        if effect is not None:
            effects.append(effect)
            effects_by_module.setdefault(
                str(exp["evaluation_module"]).split("@")[0], []
            ).append(effect)
            # 方向一致率（GLM53F-P2-2，详设 §6.4.2 明文口径）：与**假设**
            # （spec.expect）同向的占比——不是"与多数方向一致"（那个构造上
            # 恒 ≥0.5，配 0.7 门槛近乎恒真）
            expect = str(loads(exp["spec_json"], {}).get("expect", "positive"))
            # effect == 0 无方向——不计入一致率的分子或分母
            # （旧行为 (0>0)==False 在 expect=negative 时把零效应计成命中）
            expect_positive = expect != "negative"
            if effect != 0:
                dir_total += 1
                if (effect > 0) == expect_positive:
                    dir_hits += 1
        for w in loads(v.get("warnings_json"), []):
            warnings_counter[w.split("(")[0]] += 1
        evidence_all = loads(v.get("evidence_json"), {})
        for grade_key in ("performance_grade", "performance_grade_a", "performance_grade_b"):
            if evidence_all.get(grade_key):
                performance_grades.append(str(evidence_all[grade_key]))
        stats = evidence_all.get("stats") or {}
        paired = stats.get("paired") or {}
        p_val = None
        # 退化腿（零成交/全现金）的 p 值是浮点噪声，
        # **不进课题 FDR 家族**（否则"零成交"实验会被算成显著）
        if evidence_all.get("degenerate_legs"):
            p_val = None
        elif paired.get("psr_on_diff") is not None:
            # R23A-F3：p 值口径统一到**配对差序列**（与判定门同零假设、同方向）。
            # 此前用 `1 - stats.psr`（单序列 PSR：分母是实验自身方差、阈值是基准
            # 已实现 Sharpe）——平台自己在 verdict_rules 里点过名，同一份 evidence
            # 里 `paired.psr_on_diff` 现成可用。实测同族 p 值差 1.6~1.9×
            # （E0002：0.377 vs 0.201），方向随 ρ 变（高相关偏松、低相关偏保守）。
            p_val = max(0.0, min(1.0, 1.0 - float(paired["psr_on_diff"])))
        elif paired.get("delta_sharpe_band") is None and stats.get("psr") is not None:
            # 无配对证据的模块（单腿实验/无基准）退回各自口径的量
            p_val = max(0.0, min(1.0, 1.0 - float(stats["psr"])))
        elif evidence_all.get("p_value") is not None:
            p_val = max(0.0, min(1.0, float(evidence_all["p_value"])))
        elif paired.get("t_stat") is not None and paired.get("n_pairs"):
            # h2h：只有配对 t（无 psr_on_diff 时）——用单尾 t 的 p（同零假设）
            from research.stats.paired import t_sf_one_sided

            p_val = max(0.0, min(1.0, t_sf_one_sided(
                float(paired["t_stat"]), int(paired["n_pairs"]) - 1
            )))
        if p_val is not None:
            pvals.append(p_val)
        else:
            # R23A-F4：家族成员此前是"能算出 p 的实验"却按 docstring 声称
            # "课题内全部实验" → m 少计使 BH 阈值偏松（m=8→10 时阈值放大 1.25×）。
            # design 上不出 p 的模块（如 distribution）与工程失败（failed）都计入
            # 这里，如实报出，让 n_tested 可解释。
            excluded += 1

    direction_consistency = (dir_hits / dir_total) if dir_total else None

    # 复现的 verdict 分布（不作分级输入，仅审计可见）
    repro_counts: Counter = Counter()
    for exp in repro_exps:
        v = latest.get(exp["id"])
        repro_counts["no_verdict" if v is None else v["final_verdict"]] += 1

    fdr = bh_fdr(pvals, q=0.05) if pvals else []
    still_significant = sum(1 for f in fdr if f["significant"])

    # 平台分级建议
    confirmed, rejected = counts.get("confirmed", 0), counts.get("rejected", 0)
    # 无效应量可算的实验（如 distribution）不参与方向一致率卡控
    dc_ok = direction_consistency is None or direction_consistency >= 0.7
    if not latest:
        suggested = "insufficient-evidence"
    elif confirmed > 0 and rejected == 0 and dc_ok:
        suggested = "supported"
    elif rejected > confirmed:
        suggested = "refuted"
    elif confirmed > 0 and rejected > 0:
        suggested = "mixed"
    else:
        suggested = "insufficient-evidence"

    import numpy as np

    found_excellent = "excellent" in performance_grades
    found_qualified = found_excellent or "qualified" in performance_grades
    return {
        "found_qualified": found_qualified,
        "found_excellent": found_excellent,
        "performance_grades": dict(Counter(performance_grades)),
        "performance_note": (
            "已找到合格/优秀策略候选；仍不等于 production_ready"
            if found_qualified else "截至现在，未找到合格/优秀的可实盘策略"
        ),
        "verdict_counts": dict(counts),
        "effect_sizes": {
            "n": len(effects),
            "median": float(np.median(effects)) if effects else None,
            "direction_consistency": direction_consistency,
            "by_module": {
                k: {"n": len(v), "median": float(np.median(v))}
                for k, v in effects_by_module.items()
            },
            "note": "方向一致率 = 与假设（spec.expect）同向的占比（§6.4.2）；"
                    "median 为跨族混合口径，分族中位数（by_module）才可解释",
        },
        "fdr": {
            "n_tested": len(pvals),
            "still_significant": still_significant,
            # R23A-F4：家族成员 = **本课题内可算出配对/独立 p 的实验**，工程失败
            # 与设计上不出 p 的模块（如 distribution）不计入 → 如实报出被排除数，
            # 避免"n_tested < 课题实验总数"被误读成校正完整。
            "n_excluded": excluded,
        },
        "reproductions": {
            "n": len(repro_exps),
            "verdict_counts": dict(repro_counts),
            "experiments": [e["id"] for e in repro_exps],
            "note": "复现（is_reproduction=1）与原件同一份 spec，不进家族/分级"
                    "（尝试计数与 DSR 同口径）；单列于此供审计（N8：结论面不动）",
        },
        "warnings_aggregated": dict(warnings_counter),
        "suggested_grade": suggested,
        "note": "不做跨实验 p 值合并（独立性不成立）；分级建议可降不可升",
    }


def check_grade_allowed(suggested: str, author_grade: str) -> bool:
    """平台建议可降不可升 + 同向约束（评审 K3-P2-7：supported↔refuted 平级
    翻转不是降级——方向相反的结论不许顶替）。"""
    if suggested not in GRADE_STRENGTH or author_grade not in GRADE_STRENGTH:
        return False
    if {suggested, author_grade} == {"supported", "refuted"}:
        return False
    return GRADE_STRENGTH[author_grade] <= GRADE_STRENGTH[suggested]
