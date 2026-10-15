# -*- coding: utf-8 -*-
"""T008：TOM × 市场状态门控 NAV 层研究（T007 后续）。

问题：仅在非牛市（熊/震荡）执行 TOM，能否改善风险调整收益并消除 2025+ 强牛段亏损？
门控全部为先验（无样本内调参）：G_mkt=510300 SMA200 下方；G_ts=自身 trend_score≤+5；
G_mt=自身 m_trend≤+9；另含事后诊断变体 G_ts_inv（仅强牛开 TOM，由样本窗事件证据
提示，存在选择偏差，只作诊断不作建议）；组合变体 COMBO=强牛(ts>+5)持有 B&H +
非牛只执行 TOM 日历。

口径沿 T007：月末倒数第2日收盘买入、下月第3日收盘卖出；年化 252；Sharpe rf=0 实现
口径；成本=单边 10bp、在每个持有 run 的首末日各计一次。门控在 TOM 入场日（月末倒数
第2日）收盘取值——该日收盘决策、次日起持有，无未来函数。COMBO 的牛市状态用前一日
trend_score（ts[t-1]>+5）决定当日是否持有，无未来函数。

消融：每月随机连续4日（同 T007），与 TOM 用同一道门（门在随机窗开始前一日取值），
1000 种子。趋势值经 core.trend / core.rolling_bars canonical 实现（cfg=生产 strategy 行）。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "src"))

from core.trend import calculate_trend_score_series  # noqa: E402
from core.rolling_bars import rolling_period_trend_series  # noqa: E402

DB = str(REPO / "data" / "trend_quant.db")
DATA_END = "2026-09-24 23:59:59"
SYMBOLS = [("510300.SS", "沪深300ETF"), ("512100.SS", "中证1000ETF"), ("159915.SZ", "创业板ETF")]
MKT = "510300.SS"
ANN = 252.0
N_SEEDS = 1000
BASE_SEED = 20261015
COST_SIDE = 0.0010
TS_TH, MT_TH = 5.0, 9.0  # 日/月趋势相位阈值（仓库标定口径）

GATES = ["none", "G_mkt", "G_ts", "G_mt", "G_ts_inv"]
GATE_LABELS = {
    "none": "TOM(无门控)",
    "G_mkt": "TOM+G_mkt(510300<SMA200)",
    "G_ts": "TOM+G_ts(自身ts≤+5)",
    "G_mt": "TOM+G_mt(自身mt≤+9)",
    "G_ts_inv": "TOM+G_ts_inv(仅强牛,事后)",
}


def load_ohlcv(symbol: str) -> pd.DataFrame:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        df = pd.read_sql_query(
            "select time, open, high, low, close, volume from market_data_qfq "
            "where symbol=? and time<=? order by time",
            conn, params=(symbol, DATA_END),
        )
    finally:
        conn.close()
    df["time"] = pd.to_datetime(df["time"])
    return df.set_index("time")


def load_trend_cfg() -> dict:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        row = conn.execute("select value from app_config where key='strategy'").fetchone()
    finally:
        conn.close()
    return json.loads(row[0]) if row else {}


def month_ranges_of(dates: pd.DatetimeIndex) -> list[tuple[int, int]]:
    keys = [(d.year, d.month) for d in dates]
    out, s = [], 0
    for i in range(1, len(dates) + 1):
        if i == len(dates) or keys[i] != keys[s]:
            out.append((s, i - 1))
            s = i
    return out


def tom_structures(dates: pd.DatetimeIndex) -> list[tuple[int, int]]:
    """[(entry_idx, exit_idx)]：entry=月末倒数第2日，exit=下月第3日；持有日=两者之间(含)。"""
    out = []
    ranges = month_ranges_of(dates)
    for k in range(len(ranges) - 1):
        cur_s, cur_e = ranges[k]
        nxt_s, nxt_e = ranges[k + 1]
        if nxt_e - nxt_s + 1 < 3 or cur_e == cur_s:
            continue
        out.append((cur_e - 1, nxt_s + 2))
    return out


def mask_from_structs(n: int, structs: list[tuple[int, int]]) -> np.ndarray:
    m = np.zeros(n, dtype=bool)
    for e, x in structs:
        m[e + 1: x + 1] = True
    return m


def run_starts_ends(held: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    d = np.diff(np.concatenate(([False], held, [False])).astype(int))
    return np.where(d == 1)[0], np.where(d == -1)[0] - 1


def apply_costs(r: np.ndarray, held: np.ndarray) -> np.ndarray:
    """单边 COST_SIDE 计在每个持有 run 的首、末日收益上。"""
    rr = r.copy()
    starts, ends = run_starts_ends(held)
    rr[starts] -= COST_SIDE
    rr[ends] -= COST_SIDE
    return rr


def nav_metrics(r: np.ndarray) -> dict:
    held = r != 0.0
    nav = np.cumprod(1.0 + r)
    years = len(r) / ANN
    cagr = float(nav[-1] ** (1.0 / years) - 1.0)
    std = float(np.std(r, ddof=1))
    sharpe = float(np.mean(r) / std * np.sqrt(ANN)) if std > 0 else float("nan")
    peak = np.maximum.accumulate(nav)
    mdd = float(np.min(nav / peak - 1.0))
    starts, _ends = run_starts_ends(held)
    return {"cagr": cagr, "vol": float(std * np.sqrt(ANN)), "sharpe": sharpe,
            "mdd": mdd, "calmar": (cagr / abs(mdd) if mdd < 0 else float("nan")),
            "exposure": float(np.mean(held)), "runs_per_year": len(starts) / years,
            "cagr_net": float(np.prod(1.0 + apply_costs(r, held)) ** (1.0 / years) - 1.0)}


def tstat(x: np.ndarray) -> float:
    return float(np.mean(x) / (np.std(x, ddof=1) / np.sqrt(len(x)))) if len(x) > 1 else float("nan")


def build_mechanism(win_ret, entry_t, own_c, own_sma, mk_c, mk_sma, ts_v, mt_v):
    """月度TOM窗收益按入场日状态分组（无门控结构，全样本）。"""
    oc, os_, mc, ms_ = own_c[entry_t], own_sma[entry_t], mk_c[entry_t], mk_sma[entry_t]
    tv, mv = ts_v[entry_t], mt_v[entry_t]

    def grp(mask):
        sel = win_ret[mask]
        return {"n": int(mask.sum()),
                "mean": (float(sel.mean()) if len(sel) else None),
                "win": (float((sel > 0).mean()) if len(sel) else None),
                "t": (tstat(sel) if len(sel) > 1 else None)}

    out = {}
    for label, v, c, s in (("自身SMA200", oc, oc, os_), ("510300SMA200", oc, mc, ms_)):
        ok = np.isfinite(s)
        out[label] = {"上方(强)": grp(ok & (c > s)), "下方(弱)": grp(ok & (c <= s)),
                      "预热": grp(~ok)}
    ok = np.isfinite(tv)
    out["自身trend_score"] = {"强牛(>+5)": grp(ok & (tv > TS_TH)),
                              "震荡[-5,+5]": grp(ok & (np.abs(tv) <= TS_TH)),
                              "弱熊(<-5)": grp(ok & (tv < -TS_TH)), "预热": grp(~ok)}
    ok = np.isfinite(mv)
    out["自身m_trend"] = {"强牛(>+9)": grp(ok & (mv > MT_TH)),
                          "震荡[-9,+9]": grp(ok & (np.abs(mv) <= MT_TH)),
                          "弱熊(<-9)": grp(ok & (mv < -MT_TH)), "预热": grp(~ok)}
    return out


def main() -> None:
    cfg = load_trend_cfg()
    mkt = load_ohlcv(MKT)
    mkt_sma = mkt["close"].rolling(200, min_periods=200).mean()

    results = []
    for sym, name in SYMBOLS:
        df = load_ohlcv(sym)
        dates = df.index
        ret = df["close"].pct_change().fillna(0.0).to_numpy()
        n = len(dates)
        structs_all = tom_structures(dates)
        tom_mask = mask_from_structs(n, structs_all)
        entry_t = np.array([e for e, _x in structs_all])

        ts_s = calculate_trend_score_series(df.reset_index(), cfg)["trend_score"]
        ts_v = np.asarray(ts_s.values, dtype=float)
        mt_v = np.asarray(
            rolling_period_trend_series(df.reset_index(), cfg, period="monthly").values, dtype=float)
        own_c = df["close"].to_numpy(dtype=float)
        own_sma = df["close"].rolling(200, min_periods=200).mean().to_numpy(dtype=float)
        mk_c = mkt["close"].reindex(dates).to_numpy(dtype=float)
        mk_sma = mkt_sma.reindex(dates).to_numpy(dtype=float)

        def gate_fn(g: str, e: int) -> bool:
            if g == "none":
                return True
            if g == "G_mkt":
                return bool(mk_c[e] < mk_sma[e]) if np.isfinite(mk_sma[e]) else True
            if g == "G_ts":
                return bool(ts_v[e] <= TS_TH) if np.isfinite(ts_v[e]) else True
            if g == "G_mt":
                return bool(mt_v[e] <= MT_TH) if np.isfinite(mt_v[e]) else True
            if g == "G_ts_inv":
                return bool(ts_v[e] > TS_TH) if np.isfinite(ts_v[e]) else False
            raise ValueError(g)

        gate_pass = {g: np.array([gate_fn(g, int(e)) for e in entry_t]) for g in GATES}

        # COMBO 持有掩码：ts[t-1]>+5 → 当日持有；否则仅 TOM 窗口
        combo_held = tom_mask.copy()
        bull_prev = np.zeros(n, dtype=bool)
        bull_prev[1:] = np.where(np.isfinite(ts_v[:-1]), ts_v[:-1] > TS_TH, False)
        combo_held |= bull_prev

        win_ret = np.array([float(np.prod(1.0 + ret[e + 1: x + 1]) - 1.0) for e, x in structs_all])

        out: dict = {"symbol": sym, "name": name, "listing": str(dates[0].date()), "windows": {}}
        end_t = n - 1
        wins = [("full", 0),
                ("10y", int(np.searchsorted(dates, dates[end_t] - pd.DateOffset(years=10)))),
                ("5y", int(np.searchsorted(dates, dates[end_t] - pd.DateOffset(years=5)))),
                ("hold25", int(np.searchsorted(dates, pd.Timestamp("2025-01-01"))))]
        ranges = month_ranges_of(dates)

        for wlabel, start in wins:
            if start >= end_t:
                continue
            seg = ret[start:]
            in_w = np.array([x >= start for _e, x in structs_all])
            rows: dict = {"买入持有": nav_metrics(seg)}
            for g in GATES:
                keep = gate_pass[g] & in_w
                gstructs = [(e - start, x - start) for (e, x), k in zip(structs_all, keep) if k]
                m = mask_from_structs(len(seg), gstructs)
                mm = nav_metrics(np.where(m, seg, 0.0))
                mm["n_structs"] = len(gstructs)
                mm["gate_pass_rate"] = float(keep.sum()) / max(int(in_w.sum()), 1)
                rows[GATE_LABELS[g]] = mm
            rows["COMBO(强牛B&H+非牛TOM)"] = nav_metrics(np.where(combo_held[start:], seg, 0.0))

            # 消融：同门随机4日（门在随机窗开始前一日取值；NaN 政策与 TOM 门一致）
            rng = np.random.default_rng(BASE_SEED + 7)
            rand = {g: {"cagr": [], "sharpe": [], "mdd": []} for g in GATES if g != "G_ts_inv"}
            for _seed in range(N_SEEDS):
                picks = []
                for ms, me in ranges:
                    if me < start or me - ms + 1 < 4:
                        continue
                    st = int(rng.integers(0, me - ms - 2)) + ms
                    if st - 1 < 0:
                        continue
                    picks.append((st, st + 3))
                for g in rand:
                    gmask = np.zeros(n, dtype=bool)
                    for st, en in picks:
                        if gate_fn(g, st - 1):
                            gmask[max(st, start): en + 1] = True
                    mm = nav_metrics(np.where(gmask[start:], seg, 0.0))
                    for k in rand[g]:
                        rand[g][k].append(mm[k])

            abl = {}
            for g in GATES:
                if g not in rand:
                    continue
                tk = rows[GATE_LABELS[g]]
                sh = np.array(rand[g]["sharpe"])
                abl[GATE_LABELS[g]] = {
                    "rand_sharpe_median": float(np.median(sh)),
                    "rand_sharpe_q05": float(np.quantile(sh, 0.05)),
                    "rand_sharpe_q95": float(np.quantile(sh, 0.95)),
                    "tom_sharpe_percentile": float(np.mean(sh < tk["sharpe"])),
                    "p_random_ge_tom": float(np.mean(sh >= tk["sharpe"])),
                    "rand_cagr_median": float(np.median(rand[g]["cagr"])),
                }
            out["windows"][wlabel] = {
                "start": str(dates[start].date()), "end": str(dates[-1].date()),
                "years": round((n - start) / ANN, 2), "strategies": rows, "ablation": abl,
            }
        out["mechanism"] = build_mechanism(win_ret, entry_t, own_c, own_sma, mk_c, mk_sma, ts_v, mt_v)
        results.append(out)

    with open("results.json", "w", encoding="utf-8") as f:
        json.dump({"data_end": DATA_END, "n_seeds": N_SEEDS, "cost_side_bp": COST_SIDE * 1e4,
                   "ts_threshold": TS_TH, "mt_threshold": MT_TH, "results": results},
                  f, ensure_ascii=False, indent=1)
    print_tables(results)


def fmt(x, pct=False, scale=1.0, d=2):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    if pct:
        return f"{x * 100:.{d}f}%"
    return f"{x * scale:.{d}f}"


def print_tables(results):  # 输出层
    L = ["# T008 门控策略表（TOM × 市场状态门控 + 同门随机4日消融）\n",
         "数据截至 2026-09-24；成本单边10bp；COMBO 用前一日 trend_score 判牛；"
         "G_ts_inv 为事后诊断（选择偏差，不作建议）。\n"]
    for res in results:
        L.append(f"\n## {res['name']}（{res['symbol']}，上市 {res['listing']}）\n")
        L.append("| 窗口 | 策略 | 年化 | Sharpe | MDD | Calmar | 敞口 | run/年 | 费后年化 | 结构数 | 门通过率 |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for wl in ("full", "10y", "5y", "hold25"):
            w = res["windows"].get(wl)
            if not w:
                continue
            for sname, m in w["strategies"].items():
                L.append(f"| {wl} | {sname} | {fmt(m['cagr'], True)} | {fmt(m['sharpe'])} "
                         f"| {fmt(m['mdd'], True)} | {fmt(m['calmar'])} | {fmt(m['exposure'], True)} "
                         f"| {fmt(m['runs_per_year'], d=1)} | {fmt(m['cagr_net'], True)} "
                         f"| {m.get('n_structs', '—')} | "
                         f"{(fmt(m['gate_pass_rate'], True) if 'gate_pass_rate' in m else '—')} |")
        L.append("\n### 同门随机4日消融（N=%d）\n" % N_SEEDS)
        L.append("| 窗口 | 变体 | TOM Sharpe | 随机Sharpe中位(5%~95%) | TOM分位 | p(随机≥TOM) | 随机年化中位 |")
        L.append("|---|---|---|---|---|---|---|")
        for wl in ("full", "10y", "5y", "hold25"):
            w = res["windows"].get(wl)
            if not w:
                continue
            for sname, a in w["ablation"].items():
                L.append(f"| {wl} | {sname} | {fmt(w['strategies'][sname]['sharpe'])} "
                         f"| {fmt(a['rand_sharpe_median'])} ({fmt(a['rand_sharpe_q05'])}~{fmt(a['rand_sharpe_q95'])}) "
                         f"| {fmt(a['tom_sharpe_percentile'] * 100, d=1)}% | {fmt(a['p_random_ge_tom'], d=3)} "
                         f"| {fmt(a['rand_cagr_median'], True)} |")
        L.append("\n### 机制分组：月度TOM窗（4日）收益按入场日状态（无门控全样本结构）\n")
        L.append("| 分组 | 桶 | n | 均值 | 胜率 | t |")
        L.append("|---|---|---|---|---|---|")
        for gname, buckets in res["mechanism"].items():
            for b, st in buckets.items():
                L.append(f"| {gname} | {b} | {st['n']} | {fmt(st['mean'], True)} | "
                         f"{(fmt(st['win'], True) if st['win'] is not None else '—')} | {fmt(st['t'])} |")
    print("\n".join(L))


if __name__ == "__main__":
    main()
