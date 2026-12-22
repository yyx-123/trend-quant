"""实盘运行器（薄版，决策 3；详设 §5.7）。

**与组合回测器的关系：同一个策略对象、同一条决策代码路径**
（evaluate_exits / select_entries 共享）。差异只有四点：定时触发
（交易日 14:00）、live 模式取数（含盘中合成 bar）、只出清单不撮合、
账户状态用 manual_trades 真实记账重建。

它不是执行系统（不碰券商接口）——出清单，人执行，系统对账。执行差
（实际成交价 vs 清单基准价、未执行）反过来标定引擎的 slippage_tail
参数（架构稿 §3.2）。

现金重建口径（记账近似，已记开发日志）：cash = initial_capital − Σ 未平仓
买入成本 + Σ 已平仓卖出净额；不含出入金与实盘费用微差——对账模块每日
校准的是"执行差"，账户绝对水位以券商端为准。
"""

from __future__ import annotations

import copy
import json
from datetime import date, datetime

import numpy as np
import pandas as pd

from audit.app_logger import get_logger
from engine.models import Account, ExitOrderIntent, Position
from engine.profiles import min_buy_qty
from gateway.service import Gateway
from portfolio import library
from portfolio.backtester import (
    _build_tradability_cards,
    _needed_atr_periods,
    _precompute_atr,
    apply_delisting_settlement,
    evaluate_exits,
    instantiate_modules,
    merge_exit_intents,
    prepare_gateway_modules,
    resolve_universe_symbols_for_window,
    select_entries,
)
from portfolio.context import AccountView, DayContext, PanelView
from portfolio.strategy import parse_strategy_yaml

logger = get_logger(__name__)

LIVE_AS_OF_HOUR = 14  # 每日 14:00 前后产出清单（用户实盘习惯，架构稿 §3.2）


def rebuild_account_from_manual_trades(
    db, *, user_id: int, initial_capital: float, panel, position_risk_module
) -> Account:
    """manual_trades → Account（真实记账重建）。

    持仓止损状态按模块公式用面板数据重建（highest_since_buy 取买入以来
    最高、ATR 取买入日含当根——与回测口径一致的可重建部分全部重建）。

    同标的多次 open（存量 manual_trades 允许）：
    按 symbol 聚合——qty 求和、加权成本、entry_date 取最早——不得静默
    覆盖（旧实现现金扣了 N 笔成本、持仓只剩最后一笔，权益/heat/止损
    全部失真且被覆盖仓位失管）。
    """
    trades = db.list_manual_trades(user_id)
    open_trades = [t for t in trades if t["status"] == "open"]
    closed = [t for t in trades if t["status"] == "closed"]

    cash = float(initial_capital)
    cash -= sum(float(t["buy_price"]) * float(t["shares"]) for t in open_trades)
    for t in closed:
        cash += float(t["sell_price"] or 0.0) * float(t["shares"])  # 卖出总额
        cash -= float(t["buy_price"]) * float(t["shares"])           # 对应买入成本

    # 同标的聚合
    agg: dict[str, dict] = {}
    for t in open_trades:
        symbol = str(t["symbol"]).upper()
        qty = int(float(t["shares"]))
        buy_price = float(t["buy_price"])
        buy_date = pd.Timestamp(t["buy_date"]).date()
        slot = agg.get(symbol)
        if slot is None:
            agg[symbol] = {
                "qty": qty, "cost": qty * buy_price, "entry_price": buy_price,
                "entry_date": buy_date, "lots": [(qty, buy_date)],
            }
        else:
            slot["qty"] += qty
            slot["cost"] += qty * buy_price
            slot["entry_price"] = slot["cost"] / slot["qty"]  # 加权成本
            slot["entry_date"] = min(slot["entry_date"], buy_date)  # 最早入场
            # 逐笔留档：T+1 可卖量必须按**每笔**的买入日判定（见下）
            slot["lots"].append((qty, buy_date))
    del open_trades

    account = Account(cash=cash)
    for symbol, slot in agg.items():
        qty = int(slot["qty"])
        entry_price = float(slot["entry_price"])
        buy_date = slot["entry_date"]
        stop_state = None
        if position_risk_module is not None:
            stop_state = _rebuild_stop_state(
                position_risk_module, panel, symbol, buy_date, entry_price
            )
        # T+1（评审 DS-P2-6）：**逐笔**按买入日判定可卖量——当日买入不可卖，
        # 否则止损评估会把当日买入列进"应卖"（与 §4.2/§5.7 同路径不一致）。
        # 不能用"最早入场日"判整笔：存量允许同标的多次买入，`昨日买 1000 +
        # 今日买 1000` 若按最早日判会得到 sellable=2000（实际只有 1000 可卖），
        # 清单会下发 executable=true 的 2000 股卖出（人工照做会被券商拒），
        # shadow 现金也按 2000 股入账 → 买入清单被虚增现金放大（R12B-F3）。
        last_day = panel.dates[-1]
        sellable = int(sum(q for q, d in slot["lots"] if d < last_day))
        account.positions[symbol] = Position(
            symbol=symbol, quantity=qty, sellable_quantity=sellable,
            avg_cost=entry_price, entry_date=buy_date, entry_price=entry_price,
            stop=stop_state,
            position_risk_ref=getattr(position_risk_module, "_registered_key", ""),
        )
    return account


def rebuild_last_exit_dates(trades, *, as_of=None):
    """从全部 closed manual_trades 重建每标的最新实际卖出日；坏日期 fail closed。"""
    from types import MappingProxyType

    latest: dict[str, date] = {}
    as_of_day = pd.Timestamp(as_of).date() if as_of is not None else None
    for trade in trades:
        if trade.get("status") != "closed":
            continue
        symbol = str(trade.get("symbol") or "").strip().upper()
        raw = trade.get("sell_date")
        if not symbol or raw is None or not str(raw).strip():
            raise ValueError(f"closed manual trade has invalid sell_date: {raw!r}")
        try:
            sell_day = pd.Timestamp(str(raw)[:10]).date()
            if pd.Timestamp(str(raw)[:10]).strftime("%Y-%m-%d") != str(raw)[:10]:
                raise ValueError("invalid date")
        except (TypeError, ValueError) as exc:
            raise ValueError(f"closed manual trade has invalid sell_date: {raw!r}") from exc
        if as_of_day is not None and sell_day > as_of_day:
            raise ValueError(f"closed manual trade sell_date is after as_of: {raw!r}")
        previous = latest.get(symbol)
        if previous is None or sell_day > previous:
            latest[symbol] = sell_day
    return MappingProxyType(latest)


def last_exit_dates_from_manual_trades(db, user_id: int, *, as_of=None):
    return rebuild_last_exit_dates(db.list_manual_trades(user_id), as_of=as_of)


def _rebuild_stop_state(module, panel, symbol: str, buy_date: date, entry_price: float):
    """用面板数据重建止损状态（实盘持仓的入场信息来自 manual_trades）。

    T-1 日内路径口径（GLM53F-P1-3）：live 面板末根是当日 14:00 provisional
    bar——当日盘中虚高不得参与 highest/止损价计算（回测侧 evaluate 用 T-1
    状态判定，§5.7"同一策略对象、同一条决策代码路径"）。故状态重建截至
    T-1：末根为 provisional 时排除；post-close 重跑（末根 = 最近真实收盘）
    不排除。棘轮止损按持仓期逐日累计 max 重建（只上移语义无法由端点值推出）。
    """
    from engine.models import StopState

    col = panel._symbol_index.get(symbol)
    if col is None:
        return None
    idx = panel.date_pos(buy_date)
    upto = len(panel.dates) - 1
    if idx is None:
        return None
    provisional = getattr(panel, "provisional", None)
    last_is_provisional = bool(provisional is not None and provisional[upto, col])
    state_end = upto - 1 if last_is_provisional else upto
    state_end = max(state_end, idx)  # 当日买入（T+1 不可卖，状态仅需自洽）：用入场日
    highs = panel.data["high"][idx: state_end + 1, col]
    closes = panel.data["close"][idx: state_end + 1, col]
    highest = float(np.nanmax(highs)) if len(highs) and np.isfinite(highs).any() else entry_price
    key = getattr(module, "_registered_key", "")

    from core.indicators import atr as core_atr

    period = int(getattr(module, "atr_period", 20) or 20)

    def _atr_through(row_end: int) -> float:
        # close 列内前向填充（同口径）：复牌日 TR 含
        # 跨停牌跳空——与回测侧 _precompute_atr 一致；连续序列结果不变。
        closes = panel.data["close"][: row_end + 1, col]
        closes_ffill = pd.Series(closes).ffill().to_numpy(dtype=float)
        df = pd.DataFrame({
            "high": panel.data["high"][: row_end + 1, col],
            "low": panel.data["low"][: row_end + 1, col],
            "close": closes_ffill,
        })
        atr_series = core_atr(df, period)
        if len(atr_series):
            v = float(atr_series.iloc[-1])
            if np.isfinite(v):
                return v
        return 0.0

    atr_entry = _atr_through(idx)   # 入场日含当根（决策 6：hard_stop/breakeven 口径）
    atr_t1 = _atr_through(state_end)  # T-1（吊灯/棘轮逐日判定口径）

    if key.startswith("hard_stop"):
        mul = float(module.atr_mul)
        return StopState(stop_price=entry_price - mul * atr_entry if atr_entry > 0 else None,
                         highest_since_buy=highest, atr_at_entry=atr_entry)
    if key.startswith(("chandelier", "ratchet")):
        mul = float(module.atr_mul)
        stop = None
        if key.startswith("ratchet"):
            # 棘轮只上移：逐日候选（highest(d) − mul×ATR(d)）的累计 max
            running_high = 0.0
            for d in range(idx, state_end + 1):
                h = panel.data["high"][d, col]
                if np.isfinite(h):
                    running_high = max(running_high, float(h))
                atr_d = _atr_through(d)
                if atr_d > 0 and running_high > 0:
                    cand = running_high - mul * atr_d
                    stop = cand if stop is None else max(stop, cand)
        else:
            stop = highest - mul * atr_t1 if atr_t1 > 0 else None
        return StopState(stop_price=stop, highest_since_buy=highest, atr_at_entry=atr_entry,
                         module_state={"ratchet": key.startswith("ratchet")})
    if key.startswith("ma_stop"):
        n = int(module.n)
        valid = closes[np.isfinite(closes)]
        ma = float(valid[-n:].mean()) if len(valid) >= n else None
        return StopState(stop_price=ma, highest_since_buy=highest, atr_at_entry=atr_entry,
                         fill_mode="tail", heat_approximate=True)
    if key.startswith("any_of"):
        # 组合止损重建：any_of = 任一子模块触发即生效
        # （§5.2.8 默认语义），等价于取各成员止损价的 max。成员实例在
        # _MetaBase._subs；子模块自身无法拿到 symbol 级上下文，这里按成员
        # 类型逐个重建其 stop_price（不认识/重建不出的成员忽略并在
        # module_state 标注，供清单 caveat 判读）。
        member_stops: list[float] = []
        unknown_members: list[str] = []
        for sub, sub_key in getattr(module, "_subs", []) or []:
            sub_state = _rebuild_stop_state(sub, panel, symbol, buy_date, entry_price)
            if sub_state is not None and sub_state.stop_price is not None:
                member_stops.append(float(sub_state.stop_price))
            else:
                unknown_members.append(str(sub_key))
        combined = max(member_stops) if member_stops else None
        return StopState(
            stop_price=combined, highest_since_buy=highest, atr_at_entry=atr_entry,
            fill_mode="intraday_stop",
            module_state=(
                {"any_of_unrebuildable": unknown_members} if unknown_members else {}
            ),
        )
    # 其余模块（none/time_stop/…）：保守重建公共字段
    return StopState(stop_price=None, highest_since_buy=highest, atr_at_entry=atr_entry,
                     fill_mode=getattr(module, "_fill_mode", "intraday_stop"))


def generate_daily_list(
    db,
    *,
    strategy_version_id: str,
    user_id: int,
    as_of: datetime | None = None,
    initial_capital: float = 1_000_000.0,
    live_overlay=None,
    registry=None,
    settlement_policy="terminal_unresolved",
) -> dict:
    """产出当日目标持仓 + 应买应卖清单（只出清单，不撮合）。"""
    from portfolio.slots import REGISTRY, ensure_builtins

    registry = registry or REGISTRY
    ensure_builtins()

    row = library.require_version(db, strategy_version_id)
    config = parse_strategy_yaml(row["config_yaml"], registry)
    from portfolio.strategy import validate_strategy_preflight

    score_execution = validate_strategy_preflight(config)
    stateful_gates = [
        gate.module for gate in config.gates
        if gate.module and gate.module.startswith(("vol_target@", "drawdown_throttle@"))
    ]
    if stateful_gates:
        raise RuntimeError(
            "live portfolio state unavailable (NAV/high-water/recovery); "
            "refusing daily list for: " + ", ".join(stateful_gates)
        )

    as_of = as_of or datetime.now().replace(hour=LIVE_AS_OF_HOUR, minute=30, second=0)
    day = as_of.date()
    gateway = Gateway(db, live_overlay=live_overlay)

    # 先读持仓（manual_trades）再取面板：持仓标的必须并入取数集（B-P1-3）
    held_symbols = {
        str(t["symbol"]).upper()
        for t in db.list_manual_trades(user_id)
        if t["status"] == "open"
    }
    symbols = _live_universe_symbols(db, config, held_symbols)
    pad_start = (pd.Timestamp(day) - pd.Timedelta(days=400)).date()
    # 持仓入场日可能早于 400 天窗口：那样 `_rebuild_stop_state` 的 `date_pos(buy_date)`
    # 返回 None → stop=None → 该持仓在清单里**永不产生止损卖出意图**（R12B-F2 实测：
    # 2025-06 买入的持仓在 2026-09 的清单里止损被静默取消，只有一句 heat 语义 caveat）。
    # 把窗口起点前移到最早未平仓买入日 − 60 自然日（覆盖 ATR 预热与余量）。
    _open_buy_dates = [
        pd.Timestamp(t["buy_date"]).date()
        for t in db.list_manual_trades(user_id)
        if t["status"] == "open" and t.get("buy_date")
    ]
    if _open_buy_dates:
        pad_start = min(pad_start, min(_open_buy_dates) - pd.Timedelta(days=60))
    panel = gateway.get_panel(
        symbols=symbols, start=pad_start, end=day,
        fields=["open", "high", "low", "close", "volume", "amount"],
        adjust="qfq", as_of=as_of, mode="live",
        caller_layer="live", run_id=None,
    )
    if not panel.dates:
        raise RuntimeError(f"no market data up to {day}")
    # 数据新鲜度闸门（评审 DS-P2-5）：live 模式当日 bar 缺席（报价失败/非交易时段
    # 重跑）时，t_idx 指向昨日——清单会静默基于昨日收盘生成。交易时段内直接拒绝；
    # 盘后可接受（昨收即最新），清单带 caveat 明示。
    from core.calendar import is_trading_day as _is_td

    freshness_caveats: list[str] = []
    if panel.dates[-1] < day:
        if _is_td(day) and as_of.hour < 15:
            raise RuntimeError(
                f"live panel stale: last bar {panel.dates[-1]} < {day} "
                f"(intraday quotes unavailable)"
            )
        freshness_caveats.append(
            f"面板末日 {panel.dates[-1]} 早于决策日 {day}——清单基于最近可得收盘"
        )
    t_idx = len(panel.dates) - 1

    modules = instantiate_modules(config, registry)
    signal_mod = modules.get("signal")
    unsupported = getattr(signal_mod, "live_unsupported", [])
    if unsupported:
        raise RuntimeError(
            "condition tree contains live-unsupported stateful leaves: "
            + ", ".join(unsupported)
        )
    if signal_mod is not None and hasattr(signal_mod, "prepare"):
        signal_mod.prepare(panel)
    if any(
        hasattr(module, "prepare_with_gateway")
        for module in modules.values()
        if module is not None and not isinstance(module, list)
    ):
        bound_run = gateway.bind(as_of=as_of, caller_layer="live")
        prepare_gateway_modules(modules, bound_run, panel.symbols, pad_start)
    prisk = modules.get("position_risk")
    account = rebuild_account_from_manual_trades(
        db, user_id=user_id, initial_capital=initial_capital,
        panel=panel, position_risk_module=prisk,
    )
    meta_map = gateway.metadata.instruments(list(panel.symbols))
    terminal_event = apply_delisting_settlement(
        account, meta_map, day, settlement_policy=settlement_policy,
    )

    atr_panels = _precompute_atr(panel, _needed_atr_periods(config))
    close_today = {
        s: float(panel.data["close"][t_idx, j])
        for j, s in enumerate(panel.symbols)
        if np.isfinite(panel.data["close"][t_idx, j])
    }
    bound = gateway.bind(as_of=as_of, caller_layer="live")
    ctx = DayContext(
        date=day, as_of=as_of, gateway=bound, panel=PanelView(panel, t_idx),
        account=AccountView(account, close_today),
        data_version=gateway.data_version("qfq"),
        gate_log=[],
        extras={"atr": atr_panels},
        last_exit_dates=last_exit_dates_from_manual_trades(db, user_id, as_of=as_of),
    )
    ctx.params["_meta_map"] = meta_map
    ctx.params["_score_execution"] = score_execution

    stop_intents, signal_exits, portfolio_exits, rotation_intents, events = evaluate_exits(
        ctx, modules=modules, panel=panel, t_idx=t_idx
    )
    pending_exits = _load_pending_live_exits(
        db, strategy_version_id=strategy_version_id, user_id=user_id,
        positions=account.positions,
    )
    current_symbols = {
        i.symbol for group in (stop_intents, signal_exits, portfolio_exits, rotation_intents)
        for i in group
    }
    portfolio_exits.extend(p for p in pending_exits if p.symbol not in current_symbols)
    sells = merge_exit_intents(
        [stop_intents, signal_exits, portfolio_exits, rotation_intents],
        set(account.positions),
    )
    exited = {i.symbol for i in sells}

    _live_day = panel.dates[t_idx]
    _live_bars: dict[str, float] = {}
    if panel.provisional is not None:
        for _col, _sym in enumerate(panel.symbols):
            if bool(panel.provisional[t_idx, _col]):
                _v = float(panel.data["close"][t_idx, _col])
                if np.isfinite(_v) and _v > 0:
                    _live_bars[_sym] = _v
    cards = _build_tradability_cards(
        gateway.get_tradability(symbols=list(panel.symbols), dates=[_live_day],
                                as_of=as_of, caller_layer="live",
                                live_bars=_live_bars or None)
    )

    shadow, executable_exits = build_shadow_account(
        account, exited=exited, close_prices=close_today, cards=cards, day=_live_day,
    )
    shadow_view = AccountView(shadow, close_today)
    shadow_ctx = DayContext(
        date=day, as_of=as_of, gateway=bound, panel=PanelView(panel, t_idx),
        account=shadow_view, data_version=ctx.data_version,
        gate_log=ctx.gate_log, extras=ctx.extras,
        last_exit_dates=ctx.last_exit_dates,
    )
    shadow_ctx.params.update(ctx.params)

    _ranked, admitted = select_entries(
        shadow_ctx, modules=modules, events=events, exited_symbols=executable_exits,
        portfolio_halt_new=bool(ctx.params.get("_portfolio_halt_new")),
    )

    fill_policy = (
        modules["execution"].fill_policy() if modules.get("execution")
        else {"slippage_base": 0.002, "slippage_tail": 0.001}
    )
    slip = fill_policy["slippage_base"] + fill_policy["slippage_tail"]

    # 整手单位：quantity 意图（equal_risk 产任意浮点
    # 股数）同样必须整手对齐——回测引擎在 matcher 内做，清单路径此前只
    # int() 截断，产出 16259 这类不可执行数量。
    from engine.profiles import get_profile as _get_profile

    lot = max(int(_get_profile("cn_stock").lot_size), 1)
    sell_list = []
    for intent in sells:
        price = close_today.get(intent.symbol)
        pos = account.positions.get(intent.symbol)
        card = cards.get((panel.dates[t_idx], intent.symbol))
        sellable = int(pos.sellable_quantity) if pos else 0
        sell_list.append({
            "symbol": intent.symbol,
            # qty = **本次可执行**的股数（T+1 不可卖的当日买入部分不计入），
            # qty_total = 该标的的全部持仓——人工按 qty 下单才不会下出不可卖的量
            # （旧口径 qty=全仓 + executable=true，见 R13A-F1 的连带面）。
            "qty": sellable,
            "qty_total": int(pos.quantity) if pos else None,
            # T+1：当日买入 sellable=0，触发的止损卖出当日不可执行
            # （引擎侧会记 t1_block）——清单显式标注，人工执行不再猜。
            "sellable_qty": sellable,
            "executable": intent.symbol in executable_exits,
            "reason": intent.reason,
            "module_ref": intent.module_ref,
            "ref_price": price,
            "est_price": round(price * (1 - slip), 4) if price else None,
            "tradability": _card_dict(card),
        })
    buy_list = []
    min_order_caveats: list[str] = []
    for intent in admitted:
        price = close_today.get(intent.symbol)
        if intent.intent_type == "quantity":
            qty_est = int(intent.value // lot) * lot if intent.value else 0
        else:
            qty_est = int(intent.value / price // lot) * lot if price else 0
        # 分品种最小申报数量（R16-D-1）：科创板 200 股——低于该数的清单会让人工
        # 下出必被拒的委托；同时不得自动抬到 200（那会超预算）。
        _meta = db.get_instrument_metadata(intent.symbol) or {}
        min_qty = min_buy_qty(intent.symbol, asset_type=_meta.get("asset_type"))
        if 0 < qty_est < min_qty:
            min_order_caveats.append(
                f"{intent.symbol}: 预算只够 {qty_est} 股 < 最小申报 {min_qty} 股，本次不下单"
            )
            continue
        if qty_est <= 0:
            continue
        card = cards.get((panel.dates[t_idx], intent.symbol))
        buy_list.append({
            "symbol": intent.symbol,
            "reason": intent.reason,
            "module_ref": intent.module_ref,
            "qty": qty_est,
            "ref_price": price,
            "est_price": round(price * (1 + slip), 4) if price else None,
            "est_stop": (shadow_ctx.params.get("_est_stops") or {}).get(intent.symbol),
            "tradability": _card_dict(card),
        })

    target = {
        "as_of": as_of.isoformat(sep=" "),
        "strategy_version_id": strategy_version_id,
        "sells": sell_list,
        "buys": buy_list,
        "target_holdings": sorted(
            set(shadow.positions) | {b["symbol"] for b in buy_list}
        ),
        "gate_log": ctx.gate_log,
        "cash_est": round(shadow.cash, 2),
        "heat": None if shadow_view.heat() is None else round(shadow_view.heat(), 2),
        "pending_exits": [
            {
                "symbol": i.symbol, "decision_date": i.decision_date.isoformat(),
                "source": i.source, "reason": i.reason, "module_ref": i.module_ref,
            }
            for i in sells
        ],
        "terminal_events": [terminal_event] if terminal_event else [],
        "caveats": [
            *freshness_caveats,
            *min_order_caveats,
            *_live_caveats(config),
            # 组合止损重建不全（如 any_of 含 time_stop/breakeven 等
            # 无止损价成员）时，heat/heat_cap 语义受限必须显式可见
            *_unrebuildable_stop_caveats(account),
        ],
    }
    # 实盘运行档案（§4.1 + 评审 DS-P3-4）：清单挂 run 级血缘锚点
    from engine.engine import new_run_id as _new_run_id
    from engine.store import EngineStore as _EngineStore

    live_run_id = _new_run_id("L")
    revision_id = _new_run_id("LR")
    revision_kind = "intraday_1430" if as_of.hour < 15 else "eod"
    with db.connect() as conn:
        previous = conn.execute(
            """SELECT revision_id FROM portfolio_live_list_revisions
               WHERE list_date=? AND strategy_version_id=? AND user_id=? AND revision_kind=?
               ORDER BY created_at DESC, revision_id DESC LIMIT 1""",
            (day.isoformat(), strategy_version_id, int(user_id), revision_kind),
        ).fetchone()
    supersedes = previous["revision_id"] if previous else None
    target.update({
        "engine_run_id": live_run_id, "revision_id": revision_id,
        "revision_kind": revision_kind, "supersedes_revision_id": supersedes,
    })
    store = _EngineStore(db, live_run_id)
    store.begin_run(
        kind="live", strategy_ref=strategy_version_id,
        config_hash=config.config_hash(), resolved_config_yaml=config.canonical_yaml(),
        run_params={
            "list_date": day.isoformat(), "as_of": as_of.isoformat(),
            "revision_id": revision_id, "revision_kind": revision_kind,
            "score_execution": score_execution,
        },
        data_version=gateway.data_version("qfq"),
    )
    store.record_gate_log(ctx.gate_log)
    store.finish_run(status="finished")
    target_json = json.dumps(target, ensure_ascii=False, sort_keys=True)

    with db.connect() as conn:
        conn.execute(
            """INSERT INTO portfolio_live_list_revisions
               (revision_id,list_date,strategy_version_id,user_id,revision_kind,as_of,
                engine_run_id,supersedes_revision_id,target_json)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                revision_id, day.isoformat(), strategy_version_id, int(user_id),
                revision_kind, as_of.isoformat(sep=" "), live_run_id, supersedes, target_json,
            ),
        )
        conn.execute(
            """INSERT INTO portfolio_live_lists
               (list_date, strategy_version_id, user_id, as_of, engine_run_id, target_json)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, list_date, strategy_version_id)
               DO UPDATE SET as_of = excluded.as_of, target_json = excluded.target_json,
                            engine_run_id = excluded.engine_run_id""",
            (day.isoformat(), strategy_version_id, int(user_id),
             as_of.isoformat(sep=" "),
             live_run_id, target_json),
        )
    gateway.flush_audit()
    return target


def build_shadow_account(account: Account, *, exited: set[str], close_prices: dict,
                         cards: dict, day) -> tuple[Account, set[str]]:
    """只把 T+1 可卖且非停牌/跌停的真实可执行退出计入影子现金。"""
    shadow = Account(cash=account.cash)
    executable: set[str] = set()
    for symbol, pos in account.positions.items():
        if symbol not in exited:
            shadow.positions[symbol] = pos
            continue
        price = close_prices.get(symbol)
        sellable = int(getattr(pos, "sellable_quantity", pos.quantity) or 0)
        card = cards.get((day, symbol))
        tradable = bool(
            card is not None and not card.suspended and not card.is_limit_down
            and price is not None and price > 0
        )
        released = sellable if tradable else 0
        if released > 0:
            shadow.cash += released * price
            executable.add(symbol)
        remainder = int(pos.quantity) - released
        if remainder > 0:
            rest = copy.copy(pos)
            rest.quantity = remainder
            rest.sellable_quantity = 0 if not tradable else int(pos.quantity) - released
            shadow.positions[symbol] = rest
    return shadow, executable


def _load_pending_live_exits(db, *, strategy_version_id, user_id, positions):
    with db.connect() as conn:
        row = conn.execute(
            """SELECT target_json FROM portfolio_live_list_revisions
               WHERE strategy_version_id=? AND user_id=?
               ORDER BY created_at DESC,revision_id DESC LIMIT 1""",
            (strategy_version_id, int(user_id)),
        ).fetchone()
    if row is None:
        return []
    pending = json.loads(row["target_json"]).get("pending_exits") or []
    out = []
    for item in pending:
        symbol = str(item.get("symbol") or "")
        if symbol not in positions:
            continue  # 真实手工卖出后持仓消失，pending 才清除
        out.append(ExitOrderIntent(
            symbol=symbol, decision_date=pd.Timestamp(item["decision_date"]).date(),
            fill_mode="tail", source=str(item.get("source") or "portfolio"),
            reason=str(item.get("reason") or "pending_exit"),
            module_ref=str(item.get("module_ref") or ""),
        ))
    return out


def _live_universe_symbols(db, config, held_symbols: set[str] | None = None) -> list[str]:
    """实盘清单的取数标的集：universe 池 ∪ 当前持仓（持仓掉出 universe 也必须
    在面板里——否则止损评估静默失管，评审 B-P1-3）。元数据经 L1.5 门面。"""
    from gateway.metadata import MetadataService

    from portfolio.registry import REGISTRY

    symbols = resolve_universe_symbols_for_window(
        MetadataService(db), config, REGISTRY
    )
    return sorted(set(symbols) | {str(s).upper() for s in (held_symbols or set())})


def reconcile_daily_list(db, *, list_date: str, strategy_version_id: str, user_id: int,
                         revision_id: str | None = None) -> dict | None:
    """对账（详设 §5.7 第 4 步）：清单 vs manual_trades 实际执行。

    应买未买 / 应卖未卖 / 成交价 vs 收盘基准价偏差 → 执行差统计
    （标定引擎 slippage_tail 的样本来源）。
    """
    with db.connect() as conn:
        if revision_id:
            row = conn.execute(
                """SELECT * FROM portfolio_live_list_revisions
                   WHERE revision_id=? AND list_date=? AND strategy_version_id=? AND user_id=?""",
                (revision_id, list_date, strategy_version_id, int(user_id)),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT * FROM portfolio_live_lists
                   WHERE list_date = ? AND strategy_version_id = ? AND user_id = ?""",
                (list_date, strategy_version_id, int(user_id)),
            ).fetchone()
    if row is None:
        return None
    target = json.loads(row["target_json"])

    trades = db.list_manual_trades(user_id)
    day_buys = [t for t in trades if str(t["buy_date"])[:10] == list_date]
    day_sells = [t for t in trades if t["status"] == "closed" and str(t.get("sell_date") or "")[:10] == list_date]

    current_revision = revision_id or target.get("revision_id")
    revision_mismatches = [
        {
            "trade_id": t["id"], "side": side,
            "actual_revision_id": t.get(f"{side}_revision_id"),
            "expected_revision_id": current_revision,
        }
        for side, rows in (("buy", day_buys), ("sell", day_sells))
        for t in rows
        if current_revision and t.get(f"{side}_revision_id") != current_revision
    ]
    eligible_buys = [
        t for t in day_buys
        if not current_revision or t.get("buy_revision_id") == current_revision
    ]
    eligible_sells = [
        t for t in day_sells
        if not current_revision or t.get("sell_revision_id") == current_revision
    ]
    buy_by_symbol = {str(t["symbol"]).upper(): t for t in eligible_buys}
    sell_by_symbol = {str(t["symbol"]).upper(): t for t in eligible_sells}

    missing_buys, missing_sells = [], []
    qty_mismatches: list[dict] = []
    price_diffs: list[dict] = []
    for item in target.get("buys", []):
        symbol = item["symbol"]
        actual = buy_by_symbol.get(symbol)
        if actual is None:
            missing_buys.append(symbol)
            continue
        if item.get("qty") and int(float(actual["shares"])) != int(item["qty"]):
            qty_mismatches.append({"symbol": symbol, "side": "buy",
                                   "target_qty": int(item["qty"]),
                                   "actual_qty": int(float(actual["shares"]))})
        # GLM53F-P2-18：对账标定对象是"实际成交价 vs **收盘基准价**"
        # （架构稿 §2.1/详设 §5.7——这是标定 slippage_tail 的样本）；
        # 用 est_price（收盘×(1±模型滑点)）当分母度量的是"实际 vs 模型预估"
        # 的残差，滑点参数自身的偏差会被吸掉
        bench = item.get("ref_price")
        if bench and bench > 0:
            diff = float(actual["buy_price"]) / bench - 1.0
            price_diffs.append({"symbol": symbol, "side": "buy", "bench_price": bench,
                                "actual_price": float(actual["buy_price"]),
                                "diff_pct": round(diff, 5)})
    for item in target.get("sells", []):
        symbol = item["symbol"]
        actual = sell_by_symbol.get(symbol)
        if actual is None:
            missing_sells.append(symbol)
            continue
        if item.get("qty") and int(float(actual["shares"])) != int(item["qty"]):
            qty_mismatches.append({"symbol": symbol, "side": "sell",
                                   "target_qty": int(item["qty"]),
                                   "actual_qty": int(float(actual["shares"]))})
        bench = item.get("ref_price")  # 收盘基准价（同上，GLM53F-P2-18）
        if bench and bench > 0 and actual.get("sell_price"):
            diff = float(actual["sell_price"]) / bench - 1.0
            price_diffs.append({"symbol": symbol, "side": "sell", "bench_price": bench,
                                "actual_price": float(actual["sell_price"]),
                                "diff_pct": round(diff, 5)})

    if revision_mismatches:
        price_diffs = []  # revision 不匹配的执行价不得进入滑点校准样本
    comparison = compare_list_revisions(
        db, list_date=list_date, strategy_version_id=strategy_version_id, user_id=user_id,
    )
    result = {
        "list_date": list_date,
        "revision_id": current_revision,
        "missing_buys": missing_buys,
        "missing_sells": missing_sells,
        "not_executed": {
            "buys": missing_buys, "sells": missing_sells,
        },
        "qty_mismatches": qty_mismatches,
        "quantity_differences": qty_mismatches,
        "price_diffs": price_diffs,
        "signal_flips": comparison["signal_flips"],
        "revision_mismatches": revision_mismatches,
        "calibration_sample_excluded": bool(revision_mismatches),
        "mean_abs_diff_pct": (
            round(float(np.mean([abs(d["diff_pct"]) for d in price_diffs])), 5)
            if price_diffs else None
        ),
    }
    with db.connect() as conn:
        result_json = json.dumps(result, ensure_ascii=False, sort_keys=True)
        if current_revision:
            conn.execute(
                "INSERT INTO portfolio_live_reconciliations(revision_id,result_json) VALUES (?,?)",
                (current_revision, result_json),
            )
        else:
            conn.execute(
                """UPDATE portfolio_live_lists
                   SET reconcile_json = ?, reconciled_at = datetime('now','localtime')
                   WHERE list_date = ? AND strategy_version_id = ? AND user_id = ?""",
                (result_json, list_date, strategy_version_id, int(user_id)),
            )
    return result


def compare_list_revisions(db, *, list_date: str, strategy_version_id: str, user_id: int) -> dict:
    """14:30/EOD 信号翻转与价格、数量差异分轴报告。"""
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT * FROM portfolio_live_list_revisions
               WHERE list_date=? AND strategy_version_id=? AND user_id=?
               ORDER BY created_at,revision_id""",
            (list_date, strategy_version_id, int(user_id)),
        ).fetchall()
    latest = {}
    for row in rows:
        latest[row["revision_kind"]] = json.loads(row["target_json"])

    def actions(target):
        return {
            (side, item["symbol"]): item
            for side, key in (("buy", "buys"), ("sell", "sells"))
            for item in (target.get(key) or [])
        }

    intraday = actions(latest.get("intraday_1430") or {})
    eod = actions(latest.get("eod") or {})
    signal_flips = [
        {"side": side, "symbol": symbol,
         "intraday": "present" if key in intraday else "absent",
         "eod": "present" if key in eod else "absent"}
        for key in sorted(set(intraday) | set(eod))
        for side, symbol in [key]
        if (key in intraday) != (key in eod)
    ]
    common = set(intraday) & set(eod)
    price_diffs, qty_mismatches = [], []
    for key in sorted(common):
        a, b = intraday[key], eod[key]
        if a.get("ref_price") != b.get("ref_price"):
            price_diffs.append({
                "side": key[0], "symbol": key[1],
                "intraday_ref_price": a.get("ref_price"), "eod_ref_price": b.get("ref_price"),
            })
        if a.get("qty") != b.get("qty"):
            qty_mismatches.append({
                "side": key[0], "symbol": key[1],
                "intraday_qty": a.get("qty"), "eod_qty": b.get("qty"),
            })
    return {
        "signal_flips": signal_flips, "price_diffs": price_diffs,
        "qty_mismatches": qty_mismatches,
        "revision_ids": {kind: target.get("revision_id") for kind, target in latest.items()},
    }



def _live_caveats(config) -> list[str]:
    """清单口径注记：依赖净值历史的组合风控门（vol_target/drawdown_throttle）
    在实盘 MVP 无净值序列可循，静默失效——清单上必须显式标注。"""
    caveats: list[str] = []
    for gate in config.gates:
        if gate.module and gate.module.startswith(("vol_target@", "drawdown_throttle@")):
            caveats.append(
                f"{gate.module} 需要组合净值历史，实盘清单 MVP 不驱动它（仅回测生效）"
            )
    return caveats


def _unrebuildable_stop_caveats(account: Account) -> list[str]:
    """持仓止损状态重建不全：any_of 中含无法重建出止损价的成员、
    或模块本身按设计无止损价——组合热与 heat_cap 的可用性受限，须标注。"""
    caveats: list[str] = []
    for symbol, pos in account.positions.items():
        if pos.stop is None or pos.stop.stop_price is None:
            unrebuildable = (pos.stop.module_state or {}).get("any_of_unrebuildable") \
                if pos.stop is not None else None
            if unrebuildable:
                caveats.append(
                    f"{symbol}: any_of 止损含重建不出 stop_price 的成员"
                    f"（{','.join(map(str, unrebuildable))}）——组合热记 None，heat_cap 不卡控"
                )
            else:
                caveats.append(
                    f"{symbol}: 持仓无止损价（position_risk={pos.position_risk_ref or 'unknown'}）"
                    "——组合热记 None，heat_cap 不卡控"
                )
    return caveats


def _card_dict(card) -> dict | None:
    if card is None:
        return None
    return {
        "suspended": bool(card.suspended),
        "is_limit_up": bool(card.is_limit_up),
        "is_limit_down": bool(card.is_limit_down),
    }
