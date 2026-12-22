"""组合级指标与报告（详设 §5.4.3）。

- 组合级：NAV 曲线 + 年化/回撤/Sharpe/Sortino/Calmar（复用
  rule_backtest/metrics.compute_summary，输入组合 NAV）；
- 业界通用补充：相对基准统计（alpha/beta/IR/TE/超额/上下行捕获率）、
  滚动 Sharpe、回撤持续期/修复时间、收益分布（偏度/峰度/尾部比/
  VaR/CVaR）、成本拖累（费用 ÷ 毛收益）；
- 组合特有：heat/槽位利用率/换手率/exposure/行业集中度时序；
- 事件级：round trips（R 倍数/MAE/MFE）、unfilled 统计（按原因）、
  风控拦截统计（按 gate）。

报告 benchmark 展示是多选（看策略在怀疑阶梯上的位置）——与 L4 实验的
"单一对照算 deltas"是两个概念（§5.4.3 口径声明）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from rule_backtest.metrics import (
    DEGENERATE_SHARPE_ABS_LIMIT as _SHARPE_GATE,
)
from rule_backtest.metrics import (
    compute_summary,
    is_degenerate_summary,
)


def daily_returns(nav_rows: list[dict]) -> pd.Series:
    df = pd.DataFrame(nav_rows)
    if df.empty:
        return pd.Series(dtype=float)
    df["date"] = pd.to_datetime(df["date"])
    df["equity"] = pd.to_numeric(df["equity"], errors="coerce")
    df = df.dropna(subset=["date", "equity"]).sort_values("date")
    return pd.Series(df["equity"].pct_change().to_numpy(), index=df["date"])


def position_count_series(positions: list[dict], nav_rows: list[dict]) -> list[dict]:
    """实际持仓数；独立于 slot_limit，空仓日按 NAV 日期轴补零。"""
    by_day: dict[str, set] = {}
    for row in positions or []:
        day = str(row.get("date") or "")[:10]
        by_day.setdefault(day, set()).add(str(row.get("symbol") or ""))
    axis = [str(r.get("date") or "")[:10] for r in nav_rows or []]
    if not axis:
        axis = sorted(by_day)
    return [{"date": day, "count": len(by_day.get(day, set()))} for day in axis]


def position_count_stats(series: list[dict]) -> dict:
    values = [int(r["count"]) for r in series or []]
    return {
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "mean": float(np.mean(values)) if values else None,
    }


def benchmark_relative(nav_rows: list[dict], bench_nav_rows: list[dict]) -> dict:
    """相对基准统计（两序列按日期对齐后计算）。"""
    rp = daily_returns(nav_rows).dropna()
    rb = daily_returns(bench_nav_rows).dropna()
    joined = pd.concat([rp.rename("p"), rb.rename("b")], axis=1).dropna()
    if len(joined) < 30:
        return {}
    p, b = joined["p"].to_numpy(), joined["b"].to_numpy()
    var_b = float(np.var(b, ddof=1))
    # 判定必须走"NAV + 年化 Sharpe"两条腿（此前只做相对方差判定，
    # 近失配带的基准（|sharpe| 数百）仍会给出 beta=-195…-67470 / capture=46.9）
    _bench_sharpe = (
        float(np.mean(b) / np.std(b, ddof=1) * np.sqrt(252.0))
        if len(b) > 1 and np.std(b, ddof=1) > 0 else None
    )
    _bench_degenerate = is_degenerate_summary(bench_nav_rows, _bench_sharpe)
    # 连带：基准腿若是"平坦"序列（零成交/全现金，方差只有浮点残差），
    # beta 会爆成 1e12 级噪声 —— 以相对方差为门槛，退化即记 None（不可用），
    # 而不是除以一个噪声方差。
    _b_scale = max(abs(float(np.mean(b))), 1e-12)
    if not _bench_degenerate and var_b > (_b_scale * 1e-6) ** 2:
        beta = float(np.cov(p, b, ddof=1)[0, 1] / var_b)
        alpha_daily = float(p.mean() - beta * b.mean())
    else:
        beta = None
        alpha_daily = None
    excess = p - b
    te = float(excess.std(ddof=1) * np.sqrt(252)) if len(excess) > 1 else 0.0
    ir = float(excess.mean() / excess.std(ddof=1) * np.sqrt(252)) if excess.std(ddof=1) > 0 else 0.0
    # 跟踪误差/信息比同样必须过闸——两条近失配腿的 excess 序列可以
    # 只有浮点残差（实测 IR = 1.4e13）。退化腿或幅值超闸一律记 None。
    if _bench_degenerate or (ir is not None and abs(ir) > _SHARPE_GATE):
        ir = None
        te = None
    up = b > 0
    down = b < 0
    # R8 复核（P3）：退化基准（零成交/全现金）下的 up/down capture 是"除以噪声均值"
    # 的无意义比值（实测 11.4）——与 beta/alpha 同口径：退化腿整组记 None
    _up_mean = float(b[up].mean()) if up.any() else 0.0
    _down_mean = float(b[down].mean()) if down.any() else 0.0
    up_capture = (
        float(p[up].mean() / _up_mean)
        if up.any() and _up_mean != 0 and not _bench_degenerate else None
    )
    down_capture = (
        float(p[down].mean() / _down_mean)
        if down.any() and _down_mean != 0 and not _bench_degenerate else None
    )
    return {
        "alpha_annual": None if alpha_daily is None else alpha_daily * 252,
        "beta": beta,
        "information_ratio": ir,
        "tracking_error": te,
        "excess_return_annual": float(excess.mean() * 252),
        "up_capture": up_capture,
        "down_capture": down_capture,
    }


def _rolling_sharpe_gated(nav_rows: list[dict], window: int) -> list[dict]:
    """滚动 Sharpe（**逐窗口**剔除退化值）。

    整序列标记抓不住"无成交前缀"：前 N 日只有计息时，落在那段里的滚动窗口仍是
    1e12 级浮点噪声，而整序列 Sharpe 正常（实测 392 条噪声窗口）。
    """
    from rule_backtest.metrics import is_degenerate_summary

    series = rolling_sharpe(nav_rows, window)
    out: list[dict] = []
    for point in series:
        hist = [r for r in nav_rows if str(r.get("date")) <= str(point.get("date"))]
        hist = hist[-window:] if len(hist) > window else hist
        if is_degenerate_summary(hist, point):
            continue
        out.append(point)
    return out


def rolling_sharpe(nav_rows: list[dict], window: int = 126) -> list[dict]:
    """滚动 Sharpe（6m=126 / 12m=252 窗口由调用方选）。"""
    r = daily_returns(nav_rows).dropna()
    if len(r) < window + 1:
        return []
    roll = r.rolling(window)
    sharpe = roll.mean() / roll.std(ddof=1) * np.sqrt(252)
    return [
        {"date": d.date().isoformat(), "sharpe": float(v)}
        for d, v in sharpe.dropna().items()
        if np.isfinite(v)
    ]


def drawdown_durations(nav_rows: list[dict]) -> dict:
    """水下曲线的时长维度：最长水下天数 + 最大回撤的修复天数。

    单位统一为**交易日**（NAV 序列的行本来就是交易日，
    修复天数此前按日历日 .days 计，与 max_underwater_days 单位不一致）。"""
    r = daily_returns(nav_rows)
    if r.empty:
        return {"max_underwater_days": 0, "max_dd_recovery_days": None}
    equity = (1.0 + r.fillna(0.0)).cumprod()
    cummax = equity.cummax()
    underwater = equity < cummax - 1e-12
    max_run = run = 0
    for flag in underwater:
        run = run + 1 if flag else 0
        max_run = max(max_run, run)
    dd = equity / cummax - 1.0
    trough = int(dd.to_numpy().argmin())
    recovery = None
    if dd.iloc[trough] < 0:
        peak_val = cummax.iloc[trough]
        after = equity.iloc[trough:]
        recovered = after[after >= peak_val - 1e-12]
        if not recovered.empty:
            # 交易日差 = 索引位置差（NAV 行即交易日轴）
            recovery = int(r.index.get_loc(recovered.index[0]) - trough)
    return {"max_underwater_days": max_run, "max_dd_recovery_days": recovery}


def return_distribution(nav_rows: list[dict]) -> dict:
    """偏度/峰度/尾部比/VaR/CVaR（日频）。"""
    r = daily_returns(nav_rows).dropna().to_numpy()
    if len(r) < 20:
        return {}
    std = float(r.std(ddof=1))
    skew = float(pd.Series(r).skew())
    kurt = float(pd.Series(r).kurt())
    var5 = float(np.percentile(r, 5))
    cvar5 = float(r[r <= var5].mean()) if (r <= var5).any() else var5
    tail = float(np.abs(np.percentile(r, 95) / var5)) if var5 != 0 else None
    return {
        "skew": skew, "kurtosis": kurt,
        "var_5": var5, "cvar_5": cvar5, "tail_ratio": tail,
        "std_daily": std,
    }


def cost_drag(fills: list[dict]) -> dict:
    """成本拖累：费用合计 ÷ 毛收益（A 股成本环境下每条规则的及格线）。"""
    total_fee = sum(_fill_fee(f) for f in fills)
    gross_pnl = 0.0
    # 毛收益 = 卖出成交额 − 买入成交额 的逐笔配对（FIFO per symbol）
    rounds = pair_round_trips(fills)
    gross_pnl = sum(r["pnl_gross"] for r in rounds)
    return {
        "total_fees": total_fee,
        # pnl_gross 本身就是费前毛利（pair_round_trips 的毛价差），
        # 此前再加一遍 total_fee 使"费前毛利"系统性虚高
        "gross_pnl_before_fees": gross_pnl,
        "cost_to_gross": (total_fee / gross_pnl) if gross_pnl > 0 else None,
    }


def _fill_price(fill: dict) -> float:
    """成交价：DB 路径键名 fill_price，回测器内存路径键名 price。"""
    value = fill.get("fill_price")
    return float(value if value is not None else fill.get("price") or 0.0)


def _fill_qty(fill: dict) -> int:
    value = fill.get("quantity")
    return int(value if value is not None else fill.get("qty") or 0)


def pair_round_trips(fills: list[dict]) -> list[dict]:
    """fills → round trips（同标的首笔买入配对随后的卖出；MVP 单仓位）。

    fills 需带 ``side``（DB 路径由 EngineStore.load_fills 联 engine_orders
    补出；内存路径由回测器直接携带）。价格/数量键名两套形态都接受：
    DB 侧是 ``fill_price``/``quantity``，回测器内存侧是 ``price``/``qty``
    （此前 docstring 声称内存路径可用，实际按 DB 键名取值 →
    KeyError）。
    """
    rounds: list[dict] = []
    open_lots: dict[str, list[dict]] = {}
    for f in fills:
        symbol = f["symbol"]
        if str(f.get("side", "")).lower() == "buy":
            open_lots.setdefault(symbol, []).append(f)
        else:
            lots = open_lots.get(symbol)
            if not lots:
                continue
            entry = lots.pop(0)
            qty = _fill_qty(f)
            entry_price = _fill_price(entry)
            exit_price = _fill_price(f)
            gross = qty * (exit_price - entry_price)
            item = {
                "symbol": symbol,
                "entry_date": f0(entry), "exit_date": f0(f),
                "entry_price": entry_price,
                "exit_price": exit_price,
                "qty": qty,
                "pnl_gross": gross,
                "pnl_net": gross - _fill_fee(entry) - _fill_fee(f),
                # R24B-F5：回合级费用合计（买卖两端），供载荷内自洽核对
                "fee_total": _fill_fee(entry) + _fill_fee(f),
            }
            item.update({
                "entry_order_id": entry.get("order_id"),
                "exit_order_id": f.get("order_id"),
                "entry_source": entry.get("source") or "signal",
                "exit_source": f.get("source") or "",
                "entry_reason": _fill_reason(entry),
                "exit_reason": _fill_reason(f),
                "entry_module_ref": _fill_module_ref(entry),
                "exit_module_ref": _fill_module_ref(f),
            })
            rounds.append(item)
    return rounds


def f0(fill: dict) -> str:
    return str(fill.get("fill_date") or fill.get("date") or "")


def _trades_from_fills(fills: list[dict]) -> list[dict]:
    """把引擎成交适配成 `compute_summary` 认的交易列表（R22A-F2）。

    买卖各算一笔——与旧栈 `trade_count`（成交笔数）同口径，也与报告里印出的
    成交明细行数一致。

    R23B-F4（P2）：卖出笔的 `pnl` 必须是**费后净额**（`compute_summary` 的既有
    契约：旧栈喂的就是 `net − qty×avg_cost`）。此前优先取传入 `round_trips` 的
    `pnl_net`、缺了退回 `pnl`——而单 run 路径传进来的引擎富化回合只有
    `pnl = qty×(exit−entry)`（**费前毛额**），于是同一份 fills 会因 round_trips
    来源不同得出**相反胜率**（实测毛 +6.0 判盈利 / 净 −9.0 判亏损，`win_rate`
    1.0 vs 0.0，`profit_factor` 999 vs 0）。这里改为**从成交本身配对算净额**
    （`pair_round_trips`），不再依赖调用方给的口径。

    R23B-F9：配对按**逐笔顺序消费**（同一标的同日出场的两笔回合各取自己的
    pnl），不再用 `(symbol, exit_date)` 当唯一键（同日双平仓会互相覆盖）。
    取不到配对的卖出（如期末未平仓/无对应买入）不写 `pnl`，按 0 计入胜率分母
    ——与引擎"未平仓不计入"接近，且不伪造盈利。
    """
    net_by_sell: list[dict] = []          # 顺序消费的净额队列（FIFO）
    for rt in pair_round_trips(fills or []):
        pnl_net = rt.get("pnl_net")
        if pnl_net is None:
            pnl_net = rt.get("pnl")
        net_by_sell.append({
            "symbol": str(rt.get("symbol", "")),
            "exit_date": str(rt.get("exit_date", ""))[:10],
            "pnl": None if pnl_net is None else float(pnl_net),
        })

    trades: list[dict] = []
    for fill in fills or []:
        symbol = str(fill.get("symbol", ""))
        side = str(fill.get("side", "")).upper()
        trade = {
            "date": f0(fill),
            "symbol": symbol,
            "side": side,
            "qty": _fill_qty(fill),
            "exec_price": _fill_price(fill),
            "commission": float(fill.get("commission", 0.0) or 0.0),
            "stamp_tax": float(fill.get("stamp_tax", 0.0) or 0.0),
        }
        if side == "SELL":
            day = str(trade["date"])[:10]
            for idx, item in enumerate(net_by_sell):
                if item["symbol"] == symbol and item["exit_date"] == day:
                    if item["pnl"] is not None:
                        trade["pnl"] = item["pnl"]
                    net_by_sell.pop(idx)   # 一笔回合只认领一笔卖出
                    break
        trades.append(trade)
    return trades


def build_report(
    db,
    *,
    market_db=None,
    run_id: str,
    nav_rows: list[dict],
    fills: list[dict],
    unfilled: list[dict],
    gate_log: list[dict],
    benchmarks: dict[str, list[dict]] | None = None,
    positions_snapshots: list[dict] | None = None,
    slot_limit: int | None = None,
    round_trips: list[dict] | None = None,
    terminal_events: list[dict] | None = None,
) -> dict:
    """汇总一份组合回测报告（完整明细，不摘要化——§6.5.0 报告完整性）。

    R8 复核（P2）：退化腿（零成交/全现金）的 Sharpe/滚动 Sharpe 是 1e6~1e13 级浮点
    噪声——它们在**本函数重新从 NAV 派生**，不经过 L4 的退化闸门，于是原样进了
    持久化的 `full_run_report`（实测 summary.sharpe=6.1e12 + 394 条滚动 Sharpe
    噪声，并被 HTTP/物化产物原样发布）。这里对同一份 NAV 再判一次退化并清零。

    R22A-F2（P2）：此前固定 `trades=[]` 喂 `compute_summary` → 报告里
    `summary.trade_count/win_rate/profit_factor/avg_holding_days/total_commission`
    全为 0，而**同一载荷**里 `evidence.trades=26`、`cost.total_fees=309.06`，
    读者会据此得出"这笔实验没交易、没成本"的相反结论（落库 6 份产物）。核心函数
    `compute_summary` 的零成交语义不动（GLM53F R1-D-5），改在调用侧把真实成交喂回去。
    """
    traded_total = _traded_amount(fills)
    summary = compute_summary(
        nav_rows, trades=_trades_from_fills(fills), turnover_total=traded_total
    )
    degenerate = is_degenerate_summary(nav_rows, summary)
    if degenerate:
        summary["sharpe"] = None
        summary["sortino"] = None
        summary["degenerate_leg"] = True
    bench_rel = {
        name: benchmark_relative(nav_rows, rows)
        for name, rows in (benchmarks or {}).items()
    }
    unfilled_by_reason: dict[str, int] = {}
    for u in unfilled:
        unfilled_by_reason[u["reason"]] = unfilled_by_reason.get(u["reason"], 0) + 1
    gate_by_name: dict[str, int] = {}
    for g in gate_log:
        gate_by_name[g["gate"]] = gate_by_name.get(g["gate"], 0) + 1

    _round_trips_out = _round_trips_with_net(round_trips, fills)
    position_counts = position_count_series(positions_snapshots or [], nav_rows)
    finite_exposure = [
        float(r["exposure"]) for r in nav_rows
        if r.get("exposure") is not None and np.isfinite(float(r["exposure"]))
    ]
    report = {
        "run_id": run_id,
        "summary": summary,
        "benchmark_relative": bench_rel,
        # R8/R9：滚动 Sharpe 的噪声是**窗口局部**的——"前 N 日无成交、之后正常"
        # 的腿整序列 Sharpe 正常，但落在无成交段里的窗口仍是 1e12 级噪声
        # （实测 392 条）。因此**逐窗口**判退化并剔除，而不是靠整序列标记。
        "rolling_sharpe_6m": _rolling_sharpe_gated(nav_rows, 126),
        "rolling_sharpe_12m": _rolling_sharpe_gated(nav_rows, 252),
        "drawdown_durations": drawdown_durations(nav_rows),
        "return_distribution": return_distribution(nav_rows),
        "cost": cost_drag(fills),
        # turnover_total = **货币成交额**（与 evaluations/backtest.py、
        # head_to_head.py 同一口径：compute_summary 内部再除以平均权益得到
        # 换手率）；turnover_ratio 是已算好的比率，供阅读方直接用。
        # 旧实现把已除过平均权益的**比率**当成交额
        # 传回 compute_summary，被再除一次 → summary.turnover 恒为真值的
        # 1/avg_equity（≈1e-6），即"假 0 换手"的第三次复发。
        "turnover_total": traded_total,
        "turnover_ratio": summary.get("turnover"),
        "heat_series": [{"date": r["date"], "heat": r.get("heat")} for r in nav_rows],
        "exposure_series": [{"date": r["date"], "exposure": r.get("exposure")} for r in nav_rows],
        "slot_utilization": _slot_utilization(positions_snapshots or [], slot_limit, nav_rows),
        "position_count_series": position_counts,
        "actual_positions": position_count_stats(position_counts),
        "average_exposure": float(np.mean(finite_exposure)) if finite_exposure else None,
        "concentration_series": _concentration_series(
            db if market_db is None else market_db, positions_snapshots or []
        ),
        # round trips：优先回测器的富化版（R 倍数/MAE/MFE）；缺省由 fills 配对。
        # R24B-F5：引擎富化版只有**毛额** `pnl`（= qty×(exit−entry)）且无费字段，
        # 与 summary 的净额口径并存会让同一载荷自相矛盾（实测最小例：round_trips
        # 说赚 5 元、summary 说胜率 0%）。这里统一补上 `pnl_net` 与 `fee_total`，
        # 明确 `pnl_basis`；数值仍以成交配对（净额）为准。
        "round_trips": _round_trips_out,
        # R25A-F3：`pnl_basis` 按**实际产出条目**推导——匹配不到净额的条目仍带毛额
        # `pnl`，此时无条件写 "net" 是误导（实测 Σpnl_net=0 而 Σgross=500）。
        "pnl_basis": (
            "net" if _round_trips_out
            and all(r.get("pnl_net") is not None for r in _round_trips_out)
            else ("net" if not _round_trips_out else "mixed")
        ),
        "unfilled_by_reason": unfilled_by_reason,
        "gate_rejections": gate_by_name,
        "trade_count": len(fills),
        "terminal_events": terminal_events or [],
    }
    return report


def _fill_fee(f: dict) -> float:
    """单笔成交的费用：`fee_total` 优先，缺失时回退 `commission + stamp_tax`。

    R24B-F9 / R25A-F4：两套键名形态都必须给同一口径——回合净额（`pair_round_trips`）
    与费用汇总（`cost_drag`）/成交额（`_traded_amount`）共用本函数，否则同一载荷里
    "回合 pnl_net 等于毛额"而"cost.total_fees 含费"会自相矛盾（实测差 21.0）。
    """
    if f.get("fee_total") is not None:
        return float(f["fee_total"])
    return float(f.get("commission", 0.0) or 0.0) + float(f.get("stamp_tax", 0.0) or 0.0)


def _fill_reason(fill: dict) -> str:
    return str(fill.get("reason") or fill.get("order_reason") or "legacy_reason_unavailable")


def _fill_module_ref(fill: dict) -> str:
    return str(fill.get("module_ref") or fill.get("order_module_ref") or "legacy_reason_unavailable")


def _round_trips_with_net(
    round_trips: list[dict] | None, fills: list[dict]
) -> list[dict]:
    """回合明细补齐 `pnl_net`/`fee_total`（R24B-F5）。

    - 传入的是报告形态（已有 `pnl_net`）→ 原样返回（只补缺的 `fee_total`）；
    - 传入的是引擎富化形态（只有毛额 `pnl`）→ 用成交配对的净额**覆盖**
      `pnl`（保留 `pnl_gross`），使同一载荷里的胜率/盈亏比口径一致。
    """
    if round_trips is None:
        return pair_round_trips(fills)
    # R25A-F2：按**逐笔顺序消费**匹配（同 symbol 同 exit_date 的两笔回合各取自己的
    # 净额）——用 (symbol, exit_date) 当唯一键会让先出现的回合被赋后一条的值
    # （实测 1489.0 → 489.0；R23B-F9 已在成交侧修过同一形态，R24 在回合侧重新引入）。
    pending = pair_round_trips(fills or [])
    out: list[dict] = []
    unmatched = 0
    for rt in round_trips:
        item = dict(rt)
        symbol = str(item.get("symbol", ""))
        exit_day = str(item.get("exit_date", ""))[:10]
        net = None
        for idx, cand in enumerate(pending):
            if (str(cand.get("symbol", "")) == symbol
                    and str(cand.get("exit_date", ""))[:10] == exit_day):
                net = pending.pop(idx)
                break
        if net is not None:
            item.setdefault("pnl_gross", item.get("pnl"))
            item["pnl_net"] = net.get("pnl_net")
            item["fee_total"] = net.get("fee_total")
            for key in (
                "entry_order_id", "exit_order_id", "entry_source", "exit_source",
                "entry_reason", "exit_reason", "entry_module_ref", "exit_module_ref",
            ):
                if net.get(key) is not None:
                    item[key] = net[key]
            if item.get("pnl") is not None and item["pnl_net"] is not None:
                item["pnl"] = item["pnl_net"]      # 净额口径（与 summary 一致）
        else:
            unmatched += 1                  # 匹配不到 → 可见（R25A-F3）
        out.append(item)
    if unmatched:
        out[0]["unmatched_round_trips"] = unmatched
    return out


def _traded_amount(fills: list[dict]) -> float:
    """成交总额（|价×量| 求和）——compute_summary 的 turnover_total 入参口径。

    比率由 compute_summary 自己算（÷平均权益）；本函数**只**返回货币总额，
    绝不预除权益（教训）。
    """
    total = 0.0
    for f in fills:
        price = f.get("fill_price", f.get("price"))
        qty = f.get("quantity", f.get("qty"))
        if price is None or qty is None:
            continue      # 缺键不静默算成 0 之外的东西（R24B-F9：两套键名都接受）
        total += abs(float(price) * int(qty))
    return total


def _slot_utilization(
    snapshots: list[dict], slot_limit: int | None, nav_rows: list[dict] | None = None
) -> list[dict]:
    """逐日槽位占用（§5.4.3）。

    日期轴以 nav_rows 为准、无持仓快照的日子记 0（此前直接由持仓
    快照派生，空仓日整天缺行 → 报告里的利用率序列有缺齿，读图会以为"没有
    数据"而不是"空仓"）。
    """
    if not slot_limit:
        return []
    by_day: dict[str, int] = {}
    for s in snapshots:
        by_day[s["date"]] = by_day.get(s["date"], 0) + 1
    axis = [str(r.get("date")) for r in (nav_rows or [])] or sorted(by_day)
    return [
        {"date": d, "held": by_day.get(d, 0), "limit": slot_limit,
         "utilization": by_day.get(d, 0) / slot_limit}
        for d in axis
    ]


def _concentration_series(db, snapshots: list[dict]) -> list[dict]:
    """行业集中度时序（§5.4.3）：逐日各 category_l2 持仓数（元数据经 L1.5 门面）。"""
    if not snapshots:
        return []
    from gateway.metadata import MetadataService

    meta = MetadataService(db).instruments([s["symbol"] for s in snapshots])
    cat_of = {s: str((m or {}).get("category_l2") or "") for s, m in meta.items()}
    by_day: dict[str, dict[str, int]] = {}
    for snap in snapshots:
        day = snap["date"]
        cat = cat_of.get(snap["symbol"], "")
        by_day.setdefault(day, {})
        by_day[day][cat] = by_day[day].get(cat, 0) + 1
    return [{"date": d, "counts": counts} for d, counts in sorted(by_day.items())]
