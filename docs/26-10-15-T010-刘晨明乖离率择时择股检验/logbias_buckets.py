# -*- coding: utf-8 -*-
"""T010 描述性复刻：刘晨明乖离率（LOGBIAS20 减法版）的分组前瞻收益统计。

口径：
- 指标：logbias = (ln(close) − EMA20(ln close)) × 100（ewm span=20 adjust=False，
  列内 ffill 后计算；预热 40 根有效 bar 内不参与分组）——与平台 signal 模块
  logbias_zone@1（45c4b55）同口径。
- 数据：market_data_qfq 前复权日收盘（只读），**只取 ≤2024-12-31**（holdout
  2025+ 完全不加载，前瞻收益不越界）；为预热从 2014-01-01 起取数。
- 分组（减法版阈值）：<-5 / [-5,0) / [0,5) / [5,15] / >15。
- 前瞻收益：close[t+h]/close[t]−1，h ∈ {5,10,20,40,60}，零成本。
- 三层：
  A 择时·宽基ETF单标的：5 只宽基（510050/510300/510500/512100/159915），
    逐标的按日分组统计（均值/中位/胜率/Δvs无条件）。单标的时序有重叠窗口，
    正式检验由平台 event_study 承担，本层只做形态复刻。
  B 择时·行业ETF池：category_l2 ∈ {科技,周期资源,制造工业,金融地产,消费服务,
    医药医疗} 的 ETF（刘晨明原文追踪对象=主线行业指数的本池代理）。按日截面
    聚合：每日每桶截面均值 → 跨日均值 + 与同日日度全样本均值配对的 t。
  C 择股·全池个股：enabled 个股 + 当日近20日均成交额≥1e8（与平台
    liquidity_filter 同口径），聚合方式同 B。

输出：stdout markdown 表 + 同目录 results.json。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[4]
DB = str(REPO / "data" / "trend_quant.db")
LOAD_START = "2014-01-01"
END = "2024-12-31 23:59:59"  # time 列为文本；样本窗 2015-2024，前瞻不越界
SIGNAL_START = pd.Timestamp("2015-01-01")
EMA_N = 20
WARMUP = 2 * EMA_N
HORIZONS = (5, 10, 20, 40, 60)
BUCKET_EDGES = (-np.inf, -5.0, 0.0, 5.0, 15.0, np.inf)
BUCKET_NAMES = ("<-5", "[-5,0)", "[0,5)", "[5,15]", ">15")
BROAD_ETFS = [
    ("510050.SS", "上证50"),
    ("510300.SS", "沪深300"),
    ("510500.SS", "中证500"),
    ("512100.SS", "中证1000"),
    ("159915.SZ", "创业板"),
]
INDUSTRY_L2 = ("科技", "周期资源", "制造工业", "金融地产", "消费服务", "医药医疗")
MIN_AMOUNT20 = 1e8


def load_panel(symbols: list[str]) -> pd.DataFrame:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        q = ("select symbol, time, close from market_data_qfq "
             f"where symbol in ({','.join('?' * len(symbols))}) and time>=? and time<=? order by time")
        df = pd.read_sql(q, conn, params=[*symbols, LOAD_START, END])
    finally:
        conn.close()
    df["dt"] = pd.to_datetime(df["time"])
    return df.pivot(index="dt", columns="symbol", values="close").sort_index()


def load_amount_panel(symbols: list[str]) -> pd.DataFrame:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        q = ("select symbol, time, amount from market_data_qfq "
             f"where symbol in ({','.join('?' * len(symbols))}) and time>=? and time<=? order by time")
        df = pd.read_sql(q, conn, params=[*symbols, LOAD_START, END])
    finally:
        conn.close()
    df["dt"] = pd.to_datetime(df["time"])
    return df.pivot(index="dt", columns="symbol", values="amount").sort_index()


def logbias(close: pd.DataFrame) -> pd.DataFrame:
    filled = close.ffill()
    logc = np.log(filled.where(filled > 0))
    ema = logc.ewm(span=EMA_N, adjust=False).mean()
    bias = (logc - ema) * 100.0
    valid = close.notna().cumsum()
    return bias.where(valid >= WARMUP)


def bucket_of(bias: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame(
        np.digitize(bias.to_numpy(), BUCKET_EDGES[1:-1]),
        index=bias.index, columns=bias.columns,
    )


def fwd_returns(close: pd.DataFrame, h: int) -> pd.DataFrame:
    return close.shift(-h) / close - 1.0


def stats_single_symbol(close: pd.Series) -> dict:
    """A 层：单标的分组统计（时序口径，含重叠窗口，仅形态参考）。"""
    df = close.to_frame("c")
    b = logbias(df)["c"]
    bk = pd.cut(b, BUCKET_EDGES, labels=BUCKET_NAMES)
    out = {}
    mask_win = b.index >= SIGNAL_START
    for h in HORIZONS:
        f = close.shift(-h) / close - 1.0
        uncond = f[mask_win].mean()
        for name in BUCKET_NAMES:
            sel = (bk == name) & mask_win
            x = f[sel].dropna()
            out.setdefault(name, {})[h] = {
                "n": int(len(x)),
                "mean": float(x.mean()) if len(x) else None,
                "median": float(x.median()) if len(x) else None,
                "winrate": float((x > 0).mean()) if len(x) else None,
                "delta_vs_uncond": float(x.mean() - uncond) if len(x) else None,
            }
    return out


def stats_pooled(close: pd.DataFrame, amount: pd.DataFrame | None) -> dict:
    """B/C 层：按日截面分桶 → 每日每桶均值 → 跨日统计 + 与同日日度均值配对 t。"""
    b = logbias(close)
    bk = bucket_of(b)
    sig_mask = b.index >= SIGNAL_START
    elig = b.notna()
    if amount is not None:
        amount = amount.reindex(index=close.index, columns=close.columns)
        amt20 = amount.rolling(20, min_periods=20).mean()
        elig &= amt20 >= MIN_AMOUNT20
    out = {}
    for h in HORIZONS:
        f = fwd_returns(close, h)
        use = elig & f.notna()
        use.loc[~sig_mask] = False
        daily_all = f.where(use).mean(axis=1)  # 当日无条件（全样本）均值
        for k, name in enumerate(BUCKET_NAMES):
            sel = use & (bk == k)
            n_obs = int(sel.to_numpy().sum())
            daily_mean = f.where(sel).mean(axis=1)
            daily_cnt = sel.sum(axis=1)
            active = daily_cnt >= 3  # 截面至少 3 只才算一个有效日
            dm = daily_mean[active]
            base = daily_all[active]
            diff = (dm - base).dropna()
            n_days = int(len(diff))
            t_stat = float(diff.mean() / (diff.std(ddof=1) / np.sqrt(n_days))) if n_days > 10 and diff.std(ddof=1) > 0 else None
            out.setdefault(name, {})[h] = {
                "n_obs": n_obs,
                "n_days": n_days,
                "daily_mean": float(dm.mean()) if n_days else None,
                "delta_vs_daily_uncond": float(diff.mean()) if n_days else None,
                "t_paired_daily": t_stat,
                "day_winrate": float((diff > 0).mean()) if n_days else None,
            }
    return out


def main() -> None:
    results: dict = {"meta": {
        "indicator": f"(ln(close)-EMA{EMA_N}(ln close))*100",
        "buckets": BUCKET_NAMES, "horizons": HORIZONS,
        "window": "2015-01-01~2024-12-31（数据只加载到 2024-12-31，holdout 未触碰）",
        "warmup_bars": WARMUP,
    }}

    # ---- A 层：宽基 ETF 单标的 ----
    symbols = [s for s, _ in BROAD_ETFS]
    panel = load_panel(symbols)
    layer_a: dict = {}
    for s, label in BROAD_ETFS:
        if s not in panel.columns:
            continue
        layer_a[f"{s} {label}"] = stats_single_symbol(panel[s].dropna())
    results["A_broad_etf"] = layer_a

    # ---- B 层：行业 ETF 池 ----
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "select symbol from instrument_metadata where asset_type='etf' and enabled=1 "
            f"and category_l2 in ({','.join('?' * len(INDUSTRY_L2))})", INDUSTRY_L2,
        ).fetchall()
    finally:
        conn.close()
    etf_syms = [r[0] for r in rows]
    etf_panel = load_panel(etf_syms)
    results["B_industry_etf"] = {
        "n_symbols": len(etf_syms),
        "stats": stats_pooled(etf_panel, None),
    }

    # ---- C 层：全池个股（流动性过滤） ----
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        stock_syms = [r[0] for r in conn.execute(
            "select symbol from instrument_metadata where asset_type='stock' and enabled=1"
        ).fetchall()]
    finally:
        conn.close()
    stock_close = load_panel(stock_syms)
    stock_amount = load_amount_panel(stock_syms)
    results["C_stock_pool"] = {
        "n_symbols": len(stock_syms),
        "stats": stats_pooled(stock_close, stock_amount),
    }

    out = Path(__file__).resolve().parent / "logbias_buckets_results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---- stdout 摘要 ----
    print(f"# LOGBIAS{EMA_N} 分组前瞻收益（样本 2015-2024，零成本）\n")
    for layer_key, layer_name in (("A_broad_etf", "A 宽基ETF（单标的时序）"),
                                  ("B_industry_etf", f"B 行业ETF池（{results['B_industry_etf']['n_symbols']}只，日截面聚合）"),
                                  ("C_stock_pool", f"C 全池个股（{results['C_stock_pool']['n_symbols']}只+流动性1e8，日截面聚合）")):
        layer = results[layer_key]
        print(f"\n## {layer_name}\n")
        if layer_key == "A_broad_etf":
            for sym, stats in layer.items():
                print(f"### {sym}")
                print("| 桶 | h | n | 均值% | 中位% | 胜率% | Δ无条件pp |")
                print("|---|---|---|---|---|---|---|")
                for name in BUCKET_NAMES:
                    for h in HORIZONS:
                        r = stats[name][h]
                        if r["n"]:
                            print(f"| {name} | {h} | {r['n']} | {r['mean']*100:.2f} | {r['median']*100:.2f} | {r['winrate']*100:.1f} | {r['delta_vs_uncond']*100:+.2f} |")
                print()
        else:
            stats = layer["stats"]
            print("| 桶 | h | 有效日 | 日度均值% | Δ日度无条件pp | 配对t | 日胜率% |")
            print("|---|---|---|---|---|---|---|")
            for name in BUCKET_NAMES:
                for h in HORIZONS:
                    r = stats[name][h]
                    if r["n_days"]:
                        t = f"{r['t_paired_daily']:.2f}" if r["t_paired_daily"] is not None else "—"
                        print(f"| {name} | {h} | {r['n_days']} | {r['daily_mean']*100:.2f} | {r['delta_vs_daily_uncond']*100:+.2f} | {t} | {r['day_winrate']*100:.1f} |")
            print()


if __name__ == "__main__":
    main()
