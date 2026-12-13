"""Root fixtures shared across all test layers.

Provides:
- Sample OHLCV bar data factories (bull / bear / sideways / short)
- Sample quote factory
- Test database path and Database instance
- Complete isolated test environment
"""

from __future__ import annotations

import os
import tempfile

# 测试环境调低 pbkdf2 迭代数（附录 B N4）：API 测试每用例建用户 + 登录，
# 默认 20 万次迭代约 +0.2s/用例；哈希串内自带迭代数，校验不受影响。
os.environ.setdefault("TREND_QUANT_PASSWORD_ITERATIONS", "1000")

# 课题文件夹根目录指到会话级临时目录（T001/N1）：课题 id（T001…）按 DB
# 自增而 research/topics/ 命名空间全局——任何用临时 DB 又忘传 topics_dir
# 的调用（服务面直连 / recompute_campaign / MCP 探测）都会向真实目录泄漏
# T001_* 文件夹并撞真实课题前缀（materialize 幂等覆盖写）。必须在任何
# research.api 导入**之前**设置（DEFAULT_TOPICS_DIR 是导入期常量）。
os.environ.setdefault(
    "TREND_QUANT_RESEARCH_TOPICS_DIR",
    tempfile.mkdtemp(prefix="rq-test-topics-"),
)

# 缺省库路径沙箱（T001 核查发现，见下方 _sandbox_default_db_path 夹具）：
# `Database(path)` 的构造函数会执行建表 DDL 与增量迁移，而 `init_db()` 的缺省
# 路径是项目根的 data/trend_quant.db——于是任何"无参 init_db()/Database()"的
# 用例都会**打开并改写生产库 schema**（每次构造 DROP+CREATE 约 30 个 append-only
# 守卫触发器；实测测试运行期间生产库 WAL 被写）。沙箱只替换"缺省库路径"这一个
# 函数，不动 TREND_QUANT_HOME——后者会连 config/（app.yaml）与 logs/ 一起搬走，
# 让 app.main 起不来（实测 FileNotFoundError）。

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest


@pytest.fixture(scope="session", autouse=True)
def _sandbox_default_db_path(tmp_path_factory):
    """把"缺省库路径"指到会话级临时目录，生产库不再被测试构造/迁移。

    背景（T001 核查）：`Database.__init__` 会跑 `_init_tables()`（含约 30 个
    append-only 守卫触发器的 DROP+CREATE）与 `_migrate_schema()`；`init_db()`
    缺省走 `core.paths.default_db_path()` = 项目根 data/trend_quant.db。因此
    `tests/unit/test_db_path_anchoring.py::test_init_db_default_is_not_cwd_relative`
    这类"无参 init_db()"的用例会**改写 6.5GB 生产库的 schema**（实测跑测试期间
    生产库 WAL 被写；迁移中途失败留下的正是"表在、守卫缺"）。

    只替换 `data.storage.db` 模块里那个引用（SQL 层真正消费的函数），
    不碰 `TREND_QUANT_HOME`：后者是 project_root 的覆盖，会把 config/app.yaml
    与 logs/ 一起搬走，app.main 直接起不来。
    """
    from data.storage import db as db_module

    sandbox = tmp_path_factory.mktemp("db-sandbox") / "data" / "trend_quant.db"
    original = db_module.default_db_path
    db_module.default_db_path = lambda: sandbox
    try:
        yield sandbox
    finally:
        db_module.default_db_path = original


@pytest.fixture(scope="session", autouse=True)
def _sandbox_research_runtime(_sandbox_default_db_path, tmp_path_factory):
    """CLI 子进程也只能看到隔离的 Research/market/topics 路径。"""
    from data.storage.db import Database

    root = tmp_path_factory.mktemp("research-runtime")
    market_path = root / "market.db"
    Database(market_path, schema_profile="market_snapshot")
    values = {
        "TREND_QUANT_RESEARCH_DB_PATH": str(root / "research.db"),
        "TREND_QUANT_RESEARCH_MARKET_DB_PATH": str(market_path),
        "TREND_QUANT_RESEARCH_TOPICS_DIR": str(root / "topics"),
    }
    previous = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield root
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.fixture(scope="session")
def default_db_sandbox(_sandbox_default_db_path):
    """沙箱库路径（需要断言"缺省库在哪"的用例显式声明依赖，别猜）。"""
    return _sandbox_default_db_path


# ---------------------------------------------------------------------------
# Sample bar‑data factories
# ---------------------------------------------------------------------------

def make_bull_bars(n_days: int = 30) -> pd.DataFrame:
    """Generate synthetic bullish OHLCV data (steady uptrend).

    Returns a DataFrame with columns: time, open, high, low, close, volume.
    """
    rng = np.random.default_rng(42)
    base = date(2025, 1, 6)  # a Monday
    records: list[dict[str, Any]] = []
    price = 10.0
    for i in range(n_days):
        day = base + pd.Timedelta(days=i)
        if day.weekday() >= 5:
            continue  # skip weekends for realism
        # 2 % daily drift upward + 1 % noise
        change = 0.02 + rng.normal(0, 0.01)
        close = price * (1 + change)
        high = close * (1 + abs(rng.normal(0, 0.005)))
        low = close * (1 - abs(rng.normal(0, 0.005)))
        open_ = price * (1 + rng.normal(0, 0.003))
        volume = rng.integers(500_000, 2_000_000)
        records.append(
            {
                "time": day.isoformat(),
                "open": round(float(open_), 4),
                "high": round(float(high), 4),
                "low": round(float(low), 4),
                "close": round(float(close), 4),
                "volume": int(volume),
            }
        )
        price = close
    return pd.DataFrame(records)


def make_bear_bars(n_days: int = 30) -> pd.DataFrame:
    """Generate synthetic bearish OHLCV data (steady downtrend)."""
    rng = np.random.default_rng(99)
    base = date(2025, 1, 6)
    records: list[dict[str, Any]] = []
    price = 100.0
    for i in range(n_days):
        day = base + pd.Timedelta(days=i)
        if day.weekday() >= 5:
            continue
        change = -0.02 + rng.normal(0, 0.01)
        close = price * (1 + change)
        high = close * (1 + abs(rng.normal(0, 0.005)))
        low = close * (1 - abs(rng.normal(0, 0.005)))
        open_ = price * (1 + rng.normal(0, 0.003))
        volume = rng.integers(500_000, 2_000_000)
        records.append(
            {
                "time": day.isoformat(),
                "open": round(float(open_), 4),
                "high": round(float(high), 4),
                "low": round(float(low), 4),
                "close": round(float(close), 4),
                "volume": int(volume),
            }
        )
        price = close
    return pd.DataFrame(records)


def make_sideways_bars(n_days: int = 30) -> pd.DataFrame:
    """Generate synthetic sideways OHLCV data (range-bound)."""
    rng = np.random.default_rng(7)
    base = date(2025, 1, 6)
    records: list[dict[str, Any]] = []
    price = 50.0
    for i in range(n_days):
        day = base + pd.Timedelta(days=i)
        if day.weekday() >= 5:
            continue
        change = rng.normal(0, 0.005)  # near-zero drift
        close = price * (1 + change)
        high = close * (1 + abs(rng.normal(0, 0.004)))
        low = close * (1 - abs(rng.normal(0, 0.004)))
        open_ = price * (1 + rng.normal(0, 0.002))
        volume = rng.integers(300_000, 1_500_000)
        records.append(
            {
                "time": day.isoformat(),
                "open": round(float(open_), 4),
                "high": round(float(high), 4),
                "low": round(float(low), 4),
                "close": round(float(close), 4),
                "volume": int(volume),
            }
        )
        price = close
    return pd.DataFrame(records)


def make_short_bars(n_days: int = 5) -> pd.DataFrame:
    """Generate bars insufficient for trend-score computation (< 22 bars)."""
    rng = np.random.default_rng(1)
    base = date(2025, 1, 6)
    records: list[dict[str, Any]] = []
    price = 10.0
    for i in range(n_days):
        day = base + pd.Timedelta(days=i)
        if day.weekday() >= 5:
            continue
        change = rng.normal(0.01, 0.01)
        close = price * (1 + change)
        records.append(
            {
                "time": day.isoformat(),
                "open": round(float(price), 4),
                "high": round(float(close * 1.01), 4),
                "low": round(float(close * 0.99), 4),
                "close": round(float(close), 4),
                "volume": 1_000_000,
            }
        )
        price = close
    return pd.DataFrame(records)


def make_flat_bars(n_days: int = 30) -> pd.DataFrame:
    """Generate bars with constant price (ATR = 0)."""
    base = date(2025, 1, 6)
    records: list[dict[str, Any]] = []
    for i in range(n_days):
        day = base + pd.Timedelta(days=i)
        if day.weekday() >= 5:
            continue
        records.append(
            {
                "time": day.isoformat(),
                "open": 10.0,
                "high": 10.0,
                "low": 10.0,
                "close": 10.0,
                "volume": 1_000_000,
            }
        )
    return pd.DataFrame(records)


# ---------------------------------------------------------------------------
# Quote factory
# ---------------------------------------------------------------------------

def make_quote(
    symbol: str = "510300.SS",
    price: float = 4.50,
    volume: int = 5_000_000,
) -> dict[str, Any]:
    """Return a standardised real‑time quote dict."""
    return {
        "symbol": symbol,
        "name": "沪深300ETF",
        "price": price,
        "open": price * 0.99,
        "high": price * 1.02,
        "low": price * 0.98,
        "pre_close": price * 0.995,
        "volume": volume,
        "amount": price * volume,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# Test‑database fixtures
# ---------------------------------------------------------------------------

@dataclass
class TestEnvironment:
    """Container for all paths in an isolated test environment."""

    root: Path
    db_path: Path
    market_dir: Path
    runtime_dir: Path
    calc_log_path: Path
    config_dir: Path


@pytest.fixture(autouse=True)
def _fresh_strategy_config_cache() -> None:
    """每个用例失效策略配置 TTL 缓存（P2-18 引入的进程级 30s 缓存不随
    测试 DB 实例区分，避免跨用例读到上一个测试的缓存值）。"""
    from core.strategy_config import invalidate_strategy_config_cache

    invalidate_strategy_config_cache()


@pytest.fixture
def test_db_path(tmp_path: Path) -> Path:
    """A unique SQLite database path inside *tmp_path*."""
    db_path = tmp_path / "data" / "test_trend_quant.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path


@pytest.fixture
def test_db(test_db_path: Path):
    """Return an isolated :class:`Database` instance.

    Does NOT mutate the global ``get_db`` singleton — each test gets
    its own Database object.
    """
    from data.storage.db import Database

    return Database(test_db_path)


@pytest.fixture
def test_env(tmp_path: Path, test_db) -> TestEnvironment:
    """Complete isolated directory tree + database.

    Creates the standard directory layout under *tmp_path* so
    integration tests can write files without touching production data.
    """
    market_dir = tmp_path / "data" / "market" / "etf"
    runtime_dir = tmp_path / "data" / "runtime_test"
    calc_log_dir = tmp_path / "logs" / "calc"
    config_dir = tmp_path / "config"

    for d in (market_dir, runtime_dir, calc_log_dir, config_dir):
        d.mkdir(parents=True, exist_ok=True)

    return TestEnvironment(
        root=tmp_path,
        db_path=test_db_path,
        market_dir=market_dir,
        runtime_dir=runtime_dir,
        calc_log_path=calc_log_dir / "calc.jsonl",
        config_dir=config_dir,
    )


# ---------------------------------------------------------------------------
# Default strategy config (matches core/strategy_config.py defaults)
# ---------------------------------------------------------------------------

@pytest.fixture
def default_cfg() -> dict:
    """Return a strategy configuration dict with default parameters."""
    from core.strategy_config import DEFAULT_STRATEGY_CONFIG

    return dict(DEFAULT_STRATEGY_CONFIG)


# ---------------------------------------------------------------------------
# 盘中 overlay 测试共享夹具（原 test_market_view 与 test_mcp_symbol_detail
# 两处近乎逐字复制，P2-25 收敛）
# ---------------------------------------------------------------------------

def make_daily_bars_ending(end_day: date, rows: int = 80) -> pd.DataFrame:
    """以 end_day 收尾的递增日 K 序列。"""
    start = end_day - timedelta(days=rows - 1)
    items = []
    price = 1.0
    for idx in range(rows):
        day = start + timedelta(days=idx)
        price += 0.01
        open_price = price
        close_price = price + (0.01 if idx % 2 == 0 else -0.004)
        items.append(
            {
                "time": day.isoformat(),
                "open": open_price,
                "high": max(open_price, close_price) + 0.02,
                "low": min(open_price, close_price) - 0.02,
                "close": close_price,
                "volume": 100000 + idx * 1000,
                "amount": 200000 + idx * 1200,
            }
        )
    return pd.DataFrame(items)


def make_fresh_quote() -> dict:
    """ts 为“今天”的新鲜报价——陈旧报价会被 is_quote_fresh 拒绝。"""
    return {
        "symbol": "518850.SS",
        "name": "Gold",
        "price": 2.0,
        "open": 1.9,
        "high": 2.1,
        "low": 1.8,
        "volume": 500000,
        "amount": 1000000,
        "ts": date.today().isoformat() + "T15:00:00",
    }


FAKE_INTRADAY_TREND_RESULT = {
    "ok": True,
    "trend_score": 1.23,
    "price_direction": 1,
    "confidence": 0.5,
    "atr": 0.1,
    "price": 2.0,
    "ma_mid": 1.9,
    "calc_details": {},
}


def no_intraday_by_default(monkeypatch) -> None:
    """默认走纯 EOD 路径，避免测试在交易时段访问实时行情。"""
    from services import stop_loss as sl

    monkeypatch.setattr(sl, "_fetch_intraday_bar", lambda symbol, df: None)
    monkeypatch.setattr(sl, "fetch_intraday_bars", lambda dfs: dict.fromkeys(dfs, None))


def poll_until_terminal(client, progress_url: str, timeout_s: float = 5.0) -> dict:
    """轮询进度接口直到非 running 终态（原 test_rule_backtest_api 与
    test_observability_logging 两份逐字重复的 helper，收敛于 conftest）。"""
    import time as _time

    deadline = _time.monotonic() + timeout_s
    while _time.monotonic() < deadline:
        resp = client.get(progress_url)
        assert resp.status_code == 200
        data = resp.json()
        if data["status"] != "running":
            return data
        _time.sleep(0.05)
    raise AssertionError("job did not reach a terminal state in time")
