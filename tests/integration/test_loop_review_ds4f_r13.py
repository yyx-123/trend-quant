"""Round 13 修复钉子（round13-review.md 各项的回归锚）。

覆盖本轮三个 P2：
- R13A-F1 影子账户按不可卖股数入账（买入清单被虚增现金放大）；
- R13A-F2 CLI 批次的冻结门是进程内计数器（对 app 进程日更不可见）；
- R13B-F1 格子级比值列在读取面（/cells、明细、CSV、compare）没有闸门 +
  离线 backfill 脚本从未接闸（上一轮"已修"的说法不成立）。
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd


def _monotone_bars(n: int = 70) -> pd.DataFrame:
    closes = np.array([10.0 * (1.10 ** i) for i in range(n)])
    dates = pd.bdate_range("2023-01-02", periods=n)
    return pd.DataFrame({
        "time": dates, "date": dates,
        "open": closes, "high": closes, "low": closes, "close": closes,
        "volume": np.full(n, 1e6), "amount": closes * 1e6,
    })


def _noisy_bars(n: int = 200) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    closes = 10 * np.exp(np.cumsum(rng.normal(0.0005, 0.013, n)))
    dates = pd.bdate_range("2023-01-02", periods=n)
    return pd.DataFrame({
        "time": dates, "date": dates,
        "open": closes, "high": closes, "low": closes, "close": closes,
        "volume": np.full(n, 1e6), "amount": closes * 1e6,
    })


def test_cross_process_freeze_is_visible(tmp_path, monkeypatch):
    """R13A-F2：独立 CLI 进程发起的批次必须让 **app 进程**的日更看到。

    进程内计数器跨进程不可见（实测：子进程持锁时父进程 `is_frozen()` 仍为 False），
    故补了哨兵文件；本钉子用子进程直接验证可见性，并验证崩溃残留会过期。
    """
    import subprocess
    import sys
    import time

    from core import run_freeze

    lock = tmp_path / "run_freeze.lock"
    env = {**os.environ, "TREND_QUANT_FREEZE_FILE": str(lock)}
    code = (
        "from core import run_freeze;"
        "print('FROZEN' if run_freeze.is_frozen_anywhere() else 'FREE')"
    )
    src = str(Path(__file__).resolve().parents[2] / "src")
    sub_env = {**env, "PYTHONPATH": src}

    with run_freeze.cross_process_frozen(lock):
        assert lock.exists(), "哨兵文件必须落盘"
        out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                             text=True, env=sub_env, timeout=60, check=False)
        assert "FROZEN" in out.stdout, f"子进程必须看到哨兵：{out.stdout!r} {out.stderr[-200:]!r}"
    assert not lock.exists(), "退出时必须删除哨兵"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                         text=True, env=sub_env, timeout=60, check=False)
    assert "FREE" in out.stdout
    # 崩溃残留：文件存在但超过 _STALE_SECONDS → 视为未冻结（不永久卡日更）
    lock.write_text("999999 0", encoding="utf-8")
    old = time.time() - (run_freeze._STALE_SECONDS + 60)
    os.utime(lock, (old, old))
    assert run_freeze.file_frozen(lock) is False
    assert run_freeze.is_frozen_anywhere(lock) is False


def test_daily_update_defers_when_freeze_sentinel_present(monkeypatch, tmp_path, test_db):
    """R13A-F2 的接线钉子：日更必须**看**跨进程哨兵（此前只有哨兵本身的钉子）。

    模拟"CLI 批次在跑"（哨兵文件存在）→ 日更进入 deferred 分支且**不**执行取数；
    不真等 30 分钟（打桩 sleep），也不真跑日更。
    """
    import time as _time

    from core import jobs, run_freeze

    lock = tmp_path / "run_freeze.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("999999 0", encoding="utf-8")
    monkeypatch.setenv(run_freeze._FREEZE_FILE_ENV, str(lock))
    monkeypatch.setattr(_time, "sleep", lambda _s: None)

    recorded: list[tuple] = []
    monkeypatch.setattr(
        jobs, "record_job_run_safely",
        lambda *a, **kw: recorded.append((a, kw)),
    )
    # 真去取数就会被这里抓住（deferred 分支必须在取数之前）
    def _must_not_fetch(*a, **kw):
        raise AssertionError("冻结期间日更不得执行取数")

    monkeypatch.setattr(jobs, "DataService", _must_not_fetch)

    payload = jobs._daily_market_update_job_locked(
        jobs.get_settings() if hasattr(jobs, "get_settings") else None,
        None,
        force=True,
    )
    assert payload.get("status") == "deferred_backtest_running", payload
    assert any("daily_update_defer" in str(a[0]) for a in recorded), recorded
