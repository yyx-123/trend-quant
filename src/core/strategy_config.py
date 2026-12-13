"""Canonical strategy/indicator parameters.

Single source of truth is the ``app_config`` DB table (key ``strategy``);
the code defaults below are the fallback and the seed for fresh databases.
Only live keys are kept here — parameters of the retired legacy engines
(momentum sections, entry thresholds, fee/slippage, lookback_days, ...)
were dropped during the storage consolidation.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from audit.app_logger import get_logger

logger = get_logger(__name__)

DEFAULT_STRATEGY_CONFIG: dict[str, Any] = {
    "adjust": "qfq",
    "n_short": 3,
    "n_mid": 5,
    "n_long": 8,
    "w_bias_short": 0.4,
    "w_bias_mid": 0.4,
    "w_bias_long": 0.2,
    "w_slope_short": 0.4,
    "w_slope_mid": 0.4,
    "w_slope_long": 0.2,
    "w_bias_norm": 0.5,
    "w_slope_norm": 0.5,
    "vol_ma_period": 20,
    "er_period": 10,
    "w_vol": 0.3,
    "w_er": 0.7,
    "atr_period": 20,
    "hard_stop_atr_mul_default": 1.5,
    "chandelier_stop_atr_mul": 2.5,
    "backtest_start_primary": "2025-01-01",
}

_LIVE_KEYS = frozenset(DEFAULT_STRATEGY_CONFIG)
_CONFIG_KEY = "strategy"

# 进程内短 TTL 缓存（P2-18）：此前被止损/看板/日更按次甚至按标的调用，
# 每次都是一次 DB 查询。30s TTL 足够覆盖配置变更的可见性；写路径经
# ``invalidate_strategy_config_cache`` 立即失效（进程外直写库最迟 TTL 后生效）。
import threading as _threading
import time as _time

_CACHE_TTL_SECONDS = 30.0
_cache_lock = _threading.Lock()
_cache_values: dict[str, tuple[dict[str, Any], float]] = {}


def invalidate_strategy_config_cache() -> None:
    """策略配置写后调用：立即失效进程内缓存。

    当前应用内无策略配置写路径（配置经 SQL/脚本直改），进程外写最迟
    TTL（30s）后生效；测试夹具每用例调用本函数保证隔离（tests/conftest.py）。
    未来新增应用内写路径时必须调用。"""

    with _cache_lock:
        _cache_values.clear()


def _cache_key(db) -> str:
    if db is None:
        return "default"
    path = getattr(db, "db_path", None)
    if path is not None:
        return str(Path(path).resolve())
    return f"object:{id(db)}"


def get_strategy_config(db=None) -> dict[str, Any]:
    """读取指定 DB 的策略配置；研究/只读路径只回退默认值，不自动 seed。"""
    now = _time.monotonic()
    key = _cache_key(db)
    with _cache_lock:
        cached = _cache_values.get(key)
        if cached is not None and now < cached[1]:
            return dict(cached[0])

    try:
        if db is None:
            from data.storage.db import get_db

            db = get_db()
        stored = db.get_config(_CONFIG_KEY, default=None)
        if isinstance(stored, dict):
            cfg = dict(DEFAULT_STRATEGY_CONFIG)
            cfg.update({k: v for k, v in stored.items() if k in _LIVE_KEYS})
        else:
            cfg = dict(DEFAULT_STRATEGY_CONFIG)
            profile = getattr(db, "schema_profile", "legacy")
            may_seed = not getattr(db, "readonly", False) and profile in {
                "legacy", "core", "production",
            }
            if may_seed:
                db.set_config(_CONFIG_KEY, dict(cfg))
    except (RuntimeError, AttributeError, sqlite3.Error) as exc:
        logger.warning("Strategy config unavailable in DB; using code defaults: %s", exc)
        return dict(DEFAULT_STRATEGY_CONFIG)

    with _cache_lock:
        _cache_values[key] = (dict(cfg), now + _CACHE_TTL_SECONDS)
    return cfg


def backfill_start_date() -> date:
    """回填起点统一口径（P2-9 附带项）：与日更任务同一配置
    （backtest_start_primary）。instrument_metadata.start_date 字段
    暂未被消费，统一以配置为准。"""
    text = str(get_strategy_config().get("backtest_start_primary", "2025-01-01"))
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return date(2025, 1, 1)
