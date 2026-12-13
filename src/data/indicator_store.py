"""Precomputed indicator store — cache-first reads with live-compute fallback.

Cache policy (master plan v1.1):
- The cache is an accelerator ONLY. Every read falls back to the live
  core implementations on miss/staleness — fallback is a permanent feature.
- Cached indicators are price/volume-derived and deterministic; stochastic
  or non-price indicators (e.g. random_uniform) never enter the cache.
- All cached rows are EOD. Intraday (not-yet-closed) bars are never
  persisted; the realtime overlay is layered on top at read time (P1.4).
- ATR has a single source: the ``atr`` column here (default param set
  locks atr_period=20). calc_stop_loss and every stop-related consumer
  must read from this column.
"""

from __future__ import annotations

import pandas as pd

from audit.app_logger import get_logger
from core import indicators as core_ind
from core.indicators import INDICATOR_FORMULA_VERSION
from core.strategy_config import get_strategy_config
from core.trend import TREND_FORMULA_VERSION, calculate_trend_score_series
from data.storage.db import get_db

logger = get_logger(__name__)

INDICATOR_COLUMNS: tuple[str, ...] = (
    "atr", "vol_ma20", "er10",
    "sma5", "sma10", "sma20", "sma60", "sma120", "sma200",
    "ema_s", "ema_m", "ema_l",
    "rsi14",
    "macd_dif", "macd_dea", "macd_hist",
    "boll_mid", "boll_up", "boll_dn",
    "rsi_avg_gain", "rsi_avg_loss",
    "macd_ema12", "macd_ema26",
    "e_bias20",
)

TREND_COLUMNS: tuple[str, ...] = (
    "trend_score", "trend_ma5", "trend_ma10", "price_direction", "confidence",
)
_CONFIG_COLUMNS = frozenset(TREND_COLUMNS) | {"ema_s", "ema_m", "ema_l"}

# ---------------------------------------------------------------------------
# Frame builder (used by the builder pipeline and by tests)
# ---------------------------------------------------------------------------


def compute_indicator_frame(df: pd.DataFrame, trend_cfg: dict | None = None) -> pd.DataFrame:
    """Compute the indicator_daily frame for one symbol's K-line history.

    ``ema_s/ema_m/ema_l`` are the EMA recursion anchors consumed by the
    intraday cached path; their spans follow the strategy config's
    n_short/n_mid/n_long.
    """
    cfg = trend_cfg or get_strategy_config()
    close = pd.to_numeric(df["close"], errors="coerce")
    volume = pd.to_numeric(df["volume"], errors="coerce") if "volume" in df.columns else pd.Series(0.0, index=df.index)

    avg_gain = _rsi_components(close, "rsi_avg_gain")
    avg_loss = _rsi_components(close, "rsi_avg_loss")

    macd_out = core_ind.macd(close, warmup=True)
    boll_out = core_ind.bollinger(close)

    frame = pd.DataFrame(
        {
            "time": df["time"],
            "atr": core_ind.atr(df, period=20),
            "vol_ma20": core_ind.sma(volume, 20),
            "er10": core_ind.efficiency_ratio(close, 10),
            "sma5": core_ind.sma(close, 5),
            "sma10": core_ind.sma(close, 10),
            "sma20": core_ind.sma(close, 20),
            "sma60": core_ind.sma(close, 60),
            "sma120": core_ind.sma(close, 120),
            "sma200": core_ind.sma(close, 200),
            "ema_s": core_ind.ema(close, int(cfg.get("n_short", 3))),
            "ema_m": core_ind.ema(close, int(cfg.get("n_mid", 5))),
            "ema_l": core_ind.ema(close, int(cfg.get("n_long", 8))),
            "rsi14": core_ind.rsi(close, 14),
            "macd_dif": macd_out["dif"],
            "macd_dea": macd_out["dea"],
            "macd_hist": macd_out["hist"],
            "boll_mid": boll_out["mid"],
            "boll_up": boll_out["up"],
            "boll_dn": boll_out["dn"],
            "rsi_avg_gain": avg_gain,
            "rsi_avg_loss": avg_loss,
            "macd_ema12": core_ind.ema(close, 12),
            "macd_ema26": core_ind.ema(close, 26),
            # 周期入列名（与 sma20/rsi14 同约定）：E-BIAS 的周期锁定 20 日，
            # 与广发策略原文及通达信复刻口径一致。
            "e_bias20": core_ind.e_bias(close, 20),
        }
    )
    return frame


def compute_trend_frame(df: pd.DataFrame, trend_cfg: dict) -> pd.DataFrame:
    """Compute the trend_daily frame for one symbol's K-line history."""
    series = calculate_trend_score_series(df, trend_cfg)
    return pd.DataFrame(
        {
            "time": df["time"],
            "trend_score": series["trend_score"],
            "trend_ma5": series["trend_ma5"],
            "trend_ma10": series["trend_ma10"],
            "price_direction": series["price_direction"],
            "confidence": series["confidence"],
        }
    )


# ---------------------------------------------------------------------------
# Live fallback computation
# ---------------------------------------------------------------------------


def _rsi_components(close: pd.Series, indicator: str) -> pd.Series:
    delta = close.diff()
    if indicator == "rsi_avg_gain":
        return delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    return (-delta).clip(lower=0.0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()


def compute_live_series(bars: pd.DataFrame, indicator: str, trend_cfg: dict | None = None) -> pd.Series:
    """Compute one indicator series live from raw K-lines (fallback path)."""
    close = pd.to_numeric(bars["close"], errors="coerce")
    volume = pd.to_numeric(bars["volume"], errors="coerce") if "volume" in bars.columns else pd.Series(0.0, index=bars.index)

    if indicator == "atr":
        out = core_ind.atr(bars, period=20)
    elif indicator == "vol_ma20":
        out = core_ind.sma(volume, 20)
    elif indicator == "er10":
        out = core_ind.efficiency_ratio(close, 10)
    elif indicator.startswith("sma"):
        out = core_ind.sma(close, int(indicator[3:]))
    elif indicator in ("ema_s", "ema_m", "ema_l"):
        # EMA 递推锚点：跨度跟随策略配置的 n_short/n_mid/n_long。
        cfg = trend_cfg or get_strategy_config()
        key, default = {"ema_s": ("n_short", 3), "ema_m": ("n_mid", 5), "ema_l": ("n_long", 8)}[indicator]
        out = core_ind.ema(close, int(cfg.get(key, default)))
    elif indicator == "rsi14":
        out = core_ind.rsi(close, 14)
    elif indicator in ("rsi_avg_gain", "rsi_avg_loss"):
        out = _rsi_components(close, indicator)
    elif indicator in ("macd_dif", "macd_dea", "macd_hist"):
        macd_out = core_ind.macd(close, warmup=True)
        out = macd_out[{"macd_dif": "dif", "macd_dea": "dea", "macd_hist": "hist"}[indicator]]
    elif indicator in ("macd_ema12", "macd_ema26"):
        out = core_ind.ema(close, int(indicator[-2:]))
    elif indicator in ("boll_mid", "boll_up", "boll_dn"):
        boll_out = core_ind.bollinger(close)
        out = boll_out[{"boll_mid": "mid", "boll_up": "up", "boll_dn": "dn"}[indicator]]
    elif indicator == "e_bias20":
        out = core_ind.e_bias(close, 20)
    elif indicator in TREND_COLUMNS:
        series = calculate_trend_score_series(bars, trend_cfg or get_strategy_config())
        out = series[indicator]
    else:
        raise ValueError(f"unknown indicator: {indicator}")

    out = out.copy()
    out.index = pd.to_datetime(bars["time"], errors="coerce")
    return out


# ---------------------------------------------------------------------------
# Cache-first reader
# ---------------------------------------------------------------------------


def _cache_fresh(symbol: str, indicator: str, db=None) -> bool:
    db = db or get_db()
    info = db.indicator_cache_info(symbol)
    market_end = db.get_market_data_summary(symbol).get("end")
    # 价格口径检查：行情内容版本（data_versions）在 qfq 原位重写时递增；
    # 缓存构建版本落后于当前行情版本即视为陈旧 —— 日期完全相同也一样。
    # 旧接口的 db（测试替身）没有版本方法时按 0 处理，退回纯日期口径。
    try:
        market_dv = db.get_data_version(db.market_data_version_name(symbol))
    except AttributeError:
        market_dv = 0
    if indicator in TREND_COLUMNS:
        if info["trend_rows"] == 0 or info["trend_version"] != TREND_FORMULA_VERSION:
            return False
        if market_dv > 0 and info.get("trend_data_version", 0) < market_dv:
            return False
        return bool(info["trend_last"] and market_end and str(info["trend_last"]) >= str(market_end))
    if info["indicator_rows"] == 0 or info["indicator_version"] != INDICATOR_FORMULA_VERSION:
        return False
    if market_dv > 0 and info.get("indicator_data_version", 0) < market_dv:
        return False
    return bool(info["indicator_last"] and market_end and str(info["indicator_last"]) >= str(market_end))


def get_series(symbol: str, indicator: str, db=None, since: str | None = None) -> pd.Series:
    """Return one indicator series for a symbol, cache-first with live fallback.

    ``since`` (ISO date) limits the cached rows returned — the live-fallback
    path is unaffected and always computes over full history.
    """
    db = db or get_db()
    symbol = str(symbol or "").strip().upper()

    if indicator in INDICATOR_COLUMNS + TREND_COLUMNS and _cache_fresh(symbol, indicator, db):
        if indicator in TREND_COLUMNS:
            frame = db.load_trend_daily(symbol, since=since)
        else:
            frame = db.load_indicator_daily(symbol)
            if since is not None and not frame.empty:
                frame = frame[frame["time"].astype(str) >= str(since)]
        if not frame.empty and indicator in frame.columns:
            out = pd.to_numeric(frame[indicator], errors="coerce")
            out.index = pd.to_datetime(frame["time"], errors="coerce")
            return out

    # 缓存未命中/过期 → live 重算回退（P2-21：回退路径补日志，原先静默——
    # 缓存长期失效时每次读都在全量重算而无人知晓）
    logger.info("indicator cache miss for %s/%s; falling back to live compute", symbol, indicator)
    bars = db.load_market_data(symbol)
    if bars.empty:
        return pd.Series(dtype=float)
    trend_cfg = get_strategy_config(db) if indicator in _CONFIG_COLUMNS else None
    return compute_live_series(bars, indicator, trend_cfg=trend_cfg)


# ---------------------------------------------------------------------------
# Bulk reader (calc_stop_loss_batch：一次上百只标的的 ATR 序列)
# ---------------------------------------------------------------------------


def _cache_fresh_map(symbols: list[str], indicator: str, db) -> set[str]:
    """批量新鲜度检查：与 ``_cache_fresh`` 同一判定口径，SQL 次数与标的数解耦。

    三条批量查询（缓存覆盖 / 行情末尾日期 / 行情内容版本）替代逐标的
    3×N 次小查询。db 替身缺少批量方法时回退逐标的 ``_cache_fresh``。
    """
    try:
        infos = db.indicator_cache_info_many(symbols)
        summaries = db.get_market_data_summary_many(symbols)
        versions = db.get_data_versions(
            [db.market_data_version_name(s) for s in symbols]
        )
    except AttributeError:
        return {s for s in symbols if _cache_fresh(s, indicator, db)}

    blank = {
        "indicator_rows": 0, "indicator_last": None,
        "indicator_version": None, "indicator_data_version": 0,
        "trend_rows": 0, "trend_last": None,
        "trend_version": None, "trend_data_version": 0,
    }
    fresh: set[str] = set()
    for symbol in symbols:
        info = infos.get(symbol, blank)
        market_end = (summaries.get(symbol) or {}).get("end")
        market_dv = versions.get(db.market_data_version_name(symbol), 0)
        if indicator in TREND_COLUMNS:
            if info["trend_rows"] == 0 or info["trend_version"] != TREND_FORMULA_VERSION:
                continue
            if market_dv > 0 and info.get("trend_data_version", 0) < market_dv:
                continue
            if info["trend_last"] and market_end and str(info["trend_last"]) >= str(market_end):
                fresh.add(symbol)
            continue
        if info["indicator_rows"] == 0 or info["indicator_version"] != INDICATOR_FORMULA_VERSION:
            continue
        if market_dv > 0 and info.get("indicator_data_version", 0) < market_dv:
            continue
        if info["indicator_last"] and market_end and str(info["indicator_last"]) >= str(market_end):
            fresh.add(symbol)
    return fresh


def get_series_bulk(
    symbols,
    indicator: str,
    db=None,
    bars_map: dict[str, pd.DataFrame] | None = None,
) -> dict[str, pd.Series]:
    """多标的批量版 ``get_series``：缓存命中部分一次批量查询，过期标的回退 live 重算。

    语义与逐只 ``get_series`` 完全一致（同一新鲜度口径、同一 live 回退），
    但 SQL 次数从 ~4×N 降为常数条。``bars_map`` 提供调用方已加载的日K，
    供 live 回退复用，避免重复读库。仅支持 ``INDICATOR_COLUMNS`` 中的指标
    （trend 列请逐只走 ``get_series``）。
    """
    if indicator not in INDICATOR_COLUMNS:
        raise ValueError(f"get_series_bulk 仅支持指标列，不支持: {indicator}")
    db = db or get_db()
    unique = [s for s in dict.fromkeys(str(s or "").strip().upper() for s in symbols) if s]
    if not unique:
        return {}

    fresh = _cache_fresh_map(unique, indicator, db)
    out: dict[str, pd.Series] = {}
    cached_symbols = [s for s in unique if s in fresh]
    if cached_symbols:
        frames = db.load_indicator_daily_many(cached_symbols, columns=("time", indicator))
        for symbol, frame in frames.items():
            if frame.empty or indicator not in frame.columns:
                continue
            series = pd.to_numeric(frame[indicator], errors="coerce")
            series.index = pd.to_datetime(frame["time"], errors="coerce")
            out[symbol] = series

    trend_cfg = get_strategy_config(db) if indicator in _CONFIG_COLUMNS else None
    for symbol in unique:
        if symbol in out:
            continue
        logger.info(
            "indicator cache miss for %s/%s; falling back to live compute", symbol, indicator
        )
        bars = (bars_map or {}).get(symbol)
        if bars is None:
            bars = db.load_market_data(symbol)
        if bars is None or bars.empty:
            out[symbol] = pd.Series(dtype=float)
        else:
            out[symbol] = compute_live_series(bars, indicator, trend_cfg=trend_cfg)
    return out
