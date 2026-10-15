# -*- coding: utf-8 -*-
"""T007 复刻+消融：宽基ETF上的 TOM（月末最后1日+下月前3日，共4个交易日持有）
vs 买入持有 vs 每月随机连续4日持有（蒙特卡洛消融）。

口径：
- 数据：market_data_qfq 前复权日收盘（只读连接），截至 2026-09-24。
- TOM 日收益口径：月末倒数第2日收盘买入、下月第3日收盘卖出 → 捕获
  {月末最后1日, 下月前3日} 共 4 个交易日的 close-to-close 收益（零成本基表）。
- 随机消融：每月在当月交易日内均匀抽一段连续4个交易日持有（不出月），
  1000 个种子；与 TOM 同构（月频、4日/月、~18% 敞口），唯一差异是日历位置。
- 年化因子 252（与平台 reports.py 一致）；Sharpe rf=0，作用在策略日收益全序列
  （非持仓日为 0，即"实现口径"）。MDD 为复权净值复利路径回撤。
- 成本敏感性：单边 c=10bp，按每结构两次交易（买+卖）在结构收益上扣减。

输出：stdout 的 markdown 表 + results.json（同目录）。
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[4]
DB = str(REPO / "data" / "trend_quant.db")
DATA_END = "2026-09-24 23:59:59"  # time 列为 'YYYY-MM-DD HH:MM:SS' 文本
SYMBOLS = [("510300.SS", "沪深300ETF", "大盘宽基"),
           ("512100.SS", "中证1000ETF", "小盘宽基"),
           ("159915.SZ", "创业板ETF", "成长宽基")]
ANN = 252.0
N_SEEDS = 1000
BASE_SEED = 20261015
COST_SIDE = 0.0010  # 单边 10bp（佣金+冲击，保守）


def load_close(symbol: str) -> pd.Series:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "select time, close from market_data_qfq where symbol=? and time<=? order by time",
            (symbol, DATA_END),
        ).fetchall()
    finally:
        conn.close()
    s = pd.Series(
        [r[1] for r in rows],
        index=pd.to_datetime([r[0] for r in rows]),
        dtype=float,
    )
    return s


def tom_held_mask(dates: pd.DatetimeIndex) -> tuple[np.ndarray, list[tuple[int, int, int]]]:
    """TOM 持有日掩码 + 结构列表 (entry_idx, exit_idx, month_key)。
    entry=月末倒数第2日（该日收盘买入），exit=下月第3日（该日收盘卖出）。
    持有日 = {月末日, 下月前3日}。"""
    n = len(dates)
    held = np.zeros(n, dtype=bool)
    keys = [(d.year, d.month) for d in dates]
    ranges = []
    s = 0
    for i in range(1, n + 1):
        if i == n or keys[i] != keys[s]:
            ranges.append((s, i - 1))
            s = i
    structures = []
    for k in range(len(ranges) - 1):
        cur_s, cur_e = ranges[k]
        nxt_s, nxt_e = ranges[k + 1]
        if nxt_e - nxt_s + 1 < 3:
            continue
        if cur_e == cur_s:
            continue  # 当月仅1日无倒数第2日
        entry_t, exit_t = cur_e - 1, nxt_s + 2
        structures.append((entry_t, exit_t, keys[cur_e]))
        held[cur_e] = True
        held[nxt_s: nxt_s + 3] = True
    return held, structures


def random_held_mask(dates: pd.DatetimeIndex, rng: np.random.Generator) -> np.ndarray:
    """每月在当月交易日里均匀抽连续4日（不出月）。"""
    n = len(dates)
    held = np.zeros(n, dtype=bool)
    keys = [(d.year, d.month) for d in dates]
    s = 0
    for i in range(1, n + 1):
        if i == n or keys[i] != keys[s]:
            e = i - 1
            m = e - s + 1
            if m >= 4:
                start = s + int(rng.integers(0, m - 3))
                held[start: start + 4] = True
            s = i
    return held


def nav_metrics(r: np.ndarray) -> dict:
    """策略日收益全序列（非持仓日=0）→ 实现口径指标。"""
    nav = np.cumprod(1.0 + r)
    n = len(r)
    years = n / ANN
    total = float(nav[-1] - 1.0)
    cagr = float(nav[-1] ** (1.0 / years) - 1.0)
    vol = float(np.std(r, ddof=1) * np.sqrt(ANN))
    sharpe = float(np.mean(r) / np.std(r, ddof=1) * np.sqrt(ANN)) if np.std(r, ddof=1) > 0 else np.nan
    peak = np.maximum.accumulate(nav)
    mdd = float(np.min(nav / peak - 1.0))
    calmar = cagr / abs(mdd) if mdd < 0 else np.nan
    return {"total_return": total, "cagr": cagr, "vol": vol, "sharpe": sharpe,
            "mdd": mdd, "calmar": calmar, "days": n, "years": years}


def monthly_window_stats(seg_ret: np.ndarray, structs: list) -> dict:
    """每个 TOM 结构（entry→exit 共4个交易日）的复利收益统计。
    structs 已重定基到窗口坐标。"""
    wins = []
    for entry_t, exit_t, _mk in structs:
        seg = seg_ret[entry_t + 1: exit_t + 1]  # 持有的4个交易日收益
        if len(seg) == 0:
            continue
        wins.append(float(np.prod(1.0 + seg) - 1.0))
    wins_arr = np.array(wins)
    t_stat = float(np.mean(wins_arr) / (np.std(wins_arr, ddof=1) / np.sqrt(len(wins_arr))))
    return {
        "n_structures": len(wins),
        "mean": float(np.mean(wins_arr)),
        "median": float(np.median(wins_arr)),
        "win_rate": float(np.mean(wins_arr > 0)),
        "t_stat_vs0": t_stat,
        "best": float(np.max(wins_arr)),
        "worst": float(np.min(wins_arr)),
    }


def annualized_excess(r_s: np.ndarray, r_b: np.ndarray, years: float) -> float:
    """几何超额：CAGR_s - CAGR_b（各自复利年化后相减）。"""
    gs = np.prod(1.0 + r_s) ** (1.0 / years) - 1.0
    gb = np.prod(1.0 + r_b) ** (1.0 / years) - 1.0
    return float(gs - gb)


def windows_for(dates: pd.DatetimeIndex) -> list[tuple[str, int]]:
    """(名称, 起始下标)。full=上市起；10y/5y 以数据末端为锚往前推；
    hold25=2025-01-01 起（holdout 段，仅作衰减定位，不参与结论）。"""
    end_t = len(dates) - 1
    out = [("full", 0)]
    for label, back in (("10y", 10), ("5y", 5)):
        cutoff = dates[end_t] - pd.DateOffset(years=back)
        idx = int(np.searchsorted(dates, cutoff))
        out.append((label, idx))
    h25 = int(np.searchsorted(dates, pd.Timestamp("2025-01-01")))
    if h25 < end_t:
        out.append(("hold25", h25))
    return out


WINDOW_ORDER = ("full", "10y", "5y", "hold25")


def run_symbol(symbol: str, name: str) -> dict:
    close = load_close(symbol)
    dates = close.index
    ret = close.pct_change().fillna(0.0).to_numpy()
    held, structures = tom_held_mask(dates)
    r_tom = np.where(held, ret, 0.0)
    r_bh = ret.copy()

    rng = np.random.default_rng(BASE_SEED)
    rand_metrics = {"cagr": [], "sharpe": [], "mdd": [], "total": []}
    for _ in range(N_SEEDS):
        m = random_held_mask(dates, rng)
        rr = np.where(m, ret, 0.0)
        mm = nav_metrics(rr)
        rand_metrics["cagr"].append(mm["cagr"])
        rand_metrics["sharpe"].append(mm["sharpe"])
        rand_metrics["mdd"].append(mm["mdd"])
        rand_metrics["total"].append(mm["total_return"])

    out: dict = {"symbol": symbol, "name": name, "listing": str(dates[0].date()),
                 "data_end": str(dates[-1].date()), "windows": {}}
    for wlabel, start in windows_for(dates):
        n = len(dates) - start
        years = n / ANN
        seg_tom = r_tom[start:]
        seg_bh = r_bh[start:]
        seg_ret = ret[start:]
        seg_held = held[start:]
        m_tom = nav_metrics(seg_tom)
        m_bh = nav_metrics(seg_bh)
        held_ret = seg_ret[seg_held]
        non_ret = seg_ret[~seg_held]
        structs = [(e - start, x - start, k) for e, x, k in structures if x >= start]
        mw = monthly_window_stats(seg_ret, structs)
        # 随机消融分布（全样本上抽；窗口版用同一种子流重抽当窗口）
        rng_w = np.random.default_rng(BASE_SEED + 1)
        w_rand = {"cagr": [], "sharpe": [], "mdd": []}
        for _ in range(N_SEEDS):
            m = random_held_mask(dates[start:], rng_w)
            rr = np.where(m, seg_ret, 0.0)
            mm = nav_metrics(rr)
            w_rand["cagr"].append(mm["cagr"])
            w_rand["sharpe"].append(mm["sharpe"])
            w_rand["mdd"].append(mm["mdd"])
        def q(vals, p):
            return float(np.quantile(vals, p))
        # TOM 在随机分布里的分位与经验 p（单尾，随机 ≥ TOM 记 1）
        p_sharpe = float(np.mean(np.array(w_rand["sharpe"]) >= m_tom["sharpe"]))
        p_cagr = float(np.mean(np.array(w_rand["cagr"]) >= m_tom["cagr"]))
        # 成本敏感性：每结构扣 2×COST_SIDE（在结构4日收益链上；structs 已是窗口坐标）
        r_tom_net = seg_tom.copy()
        for e, x, _k in structs:
            if e + 1 < len(r_tom_net):
                r_tom_net[e + 1] -= COST_SIDE
            r_tom_net[x] -= COST_SIDE
        m_tom_net = nav_metrics(r_tom_net)
        out["windows"][wlabel] = {
            "start": str(dates[start].date()), "end": str(dates[-1].date()),
            "days": n, "years": round(years, 2),
            "n_structures": len(structs),
            "tom": m_tom, "buy_hold": m_bh, "tom_net_cost10bp": m_tom_net,
            "exposure": float(np.mean(seg_held)),
            "held_day_mean": float(np.mean(held_ret)) if len(held_ret) else None,
            "nonheld_day_mean": float(np.mean(non_ret)),
            "monthly_window": mw,
            "rand_median": {k: float(np.median(v)) for k, v in w_rand.items()},
            "rand_q05": {k: q(v, 0.05) for k, v in w_rand.items()},
            "rand_q95": {k: q(v, 0.95) for k, v in w_rand.items()},
            "rand_mean_sharpe": float(np.mean(w_rand["sharpe"])),
            "tom_percentile_sharpe": float(np.mean(np.array(w_rand["sharpe"]) < m_tom["sharpe"])),
            "tom_percentile_cagr": float(np.mean(np.array(w_rand["cagr"]) < m_tom["cagr"])),
            "p_random_ge_tom_sharpe": p_sharpe,
            "p_random_ge_tom_cagr": p_cagr,
            "bh_percentile_sharpe": float(np.mean(np.array(w_rand["sharpe"]) < m_bh["sharpe"])),
            "ann_excess_vs_bh": annualized_excess(seg_tom, seg_bh, years),
            "ann_excess_vs_bh_net": annualized_excess(r_tom_net, seg_bh, years),
        }
    return out


def fmt_pct(x) -> str:
    return "—" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x*100:.2f}%"


def fmt(x, d=2) -> str:
    return "—" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x:.{d}f}"


def main() -> None:
    results = [run_symbol(sym, nm) for sym, nm, _ in SYMBOLS]
    with open("results.json", "w", encoding="utf-8") as f:
        json.dump({"data_end": DATA_END, "ann_factor": ANN, "n_seeds": N_SEEDS,
                   "cost_side_bp": COST_SIDE * 1e4, "base_seed": BASE_SEED,
                   "results": results}, f, ensure_ascii=False, indent=1)

    lines = []
    lines.append("# T007 复刻表：TOM（月末1日+月初3日）vs 买入持有 vs 随机4日\n")
    lines.append(f"数据：market_data_qfq 前复权收盘，截至 {DATA_END}；年化因子 252；Sharpe rf=0（实现口径）；零成本基表。\n")
    for res in results:
        lines.append(f"\n## {res['name']}（{res['symbol']}，上市 {res['listing']}，数据至 {res['data_end']}）\n")
        lines.append("| 窗口 | 起止 | 年数 | 策略 | 总收益 | 年化 | 波动 | Sharpe | MDD | Calmar | 敞口 |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for wl in WINDOW_ORDER:
            if wl not in res["windows"]:
                continue
            w = res["windows"][wl]
            span = f"{w['start']}~{w['end']}"
            for leg, label in (("buy_hold", "买入持有"), ("tom", "TOM"), ("tom_net_cost10bp", "TOM(费后10bp)")):
                m = w[leg]
                lines.append(
                    f"| {wl} | {span} | {w['years']} | {label} | {fmt_pct(m['total_return'])} "
                    f"| {fmt_pct(m['cagr'])} | {fmt_pct(m['vol'])} | {fmt(m['sharpe'])} "
                    f"| {fmt_pct(m['mdd'])} | {fmt(m['calmar'])} "
                    f"| {fmt_pct(w['exposure'])} |")
        lines.append("")
        lines.append("### 消融对照（同窗内每月随机连续4日，N=%d 种子）" % N_SEEDS)
        lines.append("| 窗口 | TOM 年化 | 随机4日 年化中位数(5%~95%) | TOM Sharpe | 随机4日 Sharpe 中位(5%~95%) | TOM Sharpe 分位 | p(随机≥TOM) | 年化超额vs B&H(费后) |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for wl in WINDOW_ORDER:
            if wl not in res["windows"]:
                continue
            w = res["windows"][wl]
            lines.append(
                f"| {wl} | {fmt_pct(w['tom']['cagr'])} "
                f"| {fmt_pct(w['rand_median']['cagr'])} ({fmt_pct(w['rand_q05']['cagr'])}~{fmt_pct(w['rand_q95']['cagr'])}) "
                f"| {fmt(w['tom']['sharpe'])} "
                f"| {fmt(w['rand_median']['sharpe'])} ({fmt(w['rand_q05']['sharpe'])}~{fmt(w['rand_q95']['sharpe'])}) "
                f"| {fmt(w['tom_percentile_sharpe']*100,1)}% "
                f"| {fmt(w['p_random_ge_tom_sharpe'],3)} "
                f"| {fmt_pct(w['ann_excess_vs_bh'])} ({fmt_pct(w['ann_excess_vs_bh_net'])}) |")
        lines.append("")
        lines.append("### 月度 TOM 窗口（4个交易日）收益结构")
        lines.append("| 窗口 | 结构数 | 均值 | 中位 | 胜率 | t(vs0) | 最好 | 最差 | 持仓日日均 | 非持仓日日均 |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|")
        for wl in WINDOW_ORDER:
            if wl not in res["windows"]:
                continue
            w = res["windows"][wl]
            mw = w["monthly_window"]
            lines.append(
                f"| {wl} | {mw['n_structures']} | {fmt_pct(mw['mean'])} | {fmt_pct(mw['median'])} "
                f"| {fmt_pct(mw['win_rate'])} | {fmt(mw['t_stat_vs0'])} | {fmt_pct(mw['best'])} "
                f"| {fmt_pct(mw['worst'])} | {fmt_pct(w['held_day_mean'])} | {fmt_pct(w['nonheld_day_mean'])} |")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
