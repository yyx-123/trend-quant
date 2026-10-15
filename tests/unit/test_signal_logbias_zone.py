"""logbias_zone@1 行为钉子：减法版乖离率 (lnC-EMA20(lnC))×100 的区间语义——
甜点区 [entry_low, entry_high] 状态入场、过热 >entry_high 抑制、跌穿
exit_stop 当日单次 exit、预热保护、valid_days 新鲜度、晚上市列抑制、
确定性。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from portfolio.context import PanelView
from portfolio.slots import ensure_builtins
from portfolio.slots.signal import LogbiasZoneSignal
from gateway.panel import Panel

pytestmark = pytest.mark.unit


def _expected_bias(close: np.ndarray, ema_n: int = 20) -> np.ndarray:
    """独立重算 (T,N) 乖离率矩阵（%）：列内 ffill → ln → ewm(adjust=False)。"""
    df = pd.DataFrame(close, dtype=float).ffill()
    vals = df.to_numpy(dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        logv = np.where(vals > 0, np.log(vals), np.nan)
    logc = pd.DataFrame(logv)
    ema = logc.ewm(span=ema_n, adjust=False).mean()
    return (logc - ema).to_numpy(dtype=float) * 100.0


def _panel() -> tuple[Panel, np.ndarray]:
    """300 工作日 × 4 列：甜点趋势 / 走平 / 过热 / 先涨后崩。"""
    n = 300
    days = list(pd.bdate_range("2023-01-02", periods=n).date)
    t = np.arange(n)
    close = np.full((n, 4), np.nan)
    # M00.SS：先走平 60 日，再 0.8%/日 对数线性上行 → 稳态乖离 ≈ 7.6%，
    # 上穿 5% 发生在预热期之后（valid_days=1 测试依赖这一点）
    close[:, 0] = 10.0 * np.exp(0.008 * np.maximum(t - 60, 0))
    # M01.SZ：走平 → 乖离 ≈ 0（带外）
    close[:, 1] = 10.0
    # M02.SS：2%/日 强趋势 → 稳态乖离 ≈ 19%（>15 过热）
    close[:, 2] = 10.0 * np.exp(0.020 * t)
    # M03.SS：前 150 日 0.8%/日 上行，之后 -3%/日 崩落 → 乖离下穿 -5%
    logp = np.where(t <= 150, 0.008 * t, 0.008 * 150 - 0.03 * (t - 150))
    close[:, 3] = 10.0 * np.exp(logp)
    data = {
        "open": close.copy(), "high": close * 1.01, "low": close * 0.99,
        "close": close, "volume": np.full_like(close, 1e6), "amount": np.full_like(close, 1e7),
    }
    return Panel(dates=tuple(days), symbols=("M00.SS", "M01.SZ", "M02.SS", "M03.SS"),
                 data=data, provisional=np.zeros((n, 4), dtype=bool)), close


class _Ctx:
    def __init__(self, panel, upto):
        self.panel = PanelView(panel, upto)
        self.date = panel.dates[upto]


def _scan_all(panel, module):
    from portfolio.slots.universe import UniverseMember
    module.prepare(panel)
    members = [UniverseMember(symbol=s) for s in panel.symbols]
    entries, exits = [], []
    for t in range(len(panel.dates)):
        for ev in module.scan(_Ctx(panel, t), members):
            (entries if ev.kind == "entry" else exits).append((ev.symbol, t))
    return entries, exits


def test_state_entry_matches_independent_bias():
    panel, close = _panel()
    entries, exits = _scan_all(panel, LogbiasZoneSignal({}))
    bias = _expected_bias(close)
    syms = panel.symbols
    got = {(s, t) for s, t in entries}
    want = set()
    for j, s in enumerate(syms):
        for t in range(len(panel.dates)):
            if t + 1 < 40:  # 预热 2×ema_n
                continue
            b = bias[t, j]
            if np.isfinite(b) and 5.0 <= b <= 15.0:
                want.add((s, t))
    assert got == want
    # 甜点列每天都有候选（预热后稳态在带内）
    assert sum(1 for s, _ in entries if s == "M00.SS") > 200
    # 走平列与过热列零入场
    assert not any(s == "M01.SZ" for s, _ in entries)
    assert not any(s == "M02.SS" for s, _ in entries)
    assert exits or True  # exits 由专项测试断言


def test_exit_fires_once_on_cross_day():
    panel, close = _panel()
    _, exits = _scan_all(panel, LogbiasZoneSignal({}))
    bias = _expected_bias(close)
    crash_col = 3
    below = bias[:, crash_col] < -5.0
    cross_days = [t for t in range(1, len(below)) if below[t] and not below[t - 1]]
    got = sorted(t for s, t in exits if s == "M03.SS")
    assert got == cross_days  # 下穿当日发且只发一次
    assert len(got) == 1
    # 穿越日之后乖离持续 < -5：不再重复发 exit，也无入场
    assert all(bias[t, crash_col] < -5.0 for t in range(got[0], got[0] + 10))


def test_valid_days_one_gives_pure_cross_events():
    panel, close = _panel()
    entries, _ = _scan_all(panel, LogbiasZoneSignal({"valid_days": 1}))
    bias = _expected_bias(close)
    syms = panel.symbols
    want = set()
    for j, s in enumerate(syms):
        for t in range(1, len(panel.dates)):
            if t + 1 < 40:
                continue
            b, p = bias[t, j], bias[t - 1, j]
            if np.isfinite(b) and np.isfinite(p) and p < 5.0 <= b <= 15.0:
                want.add((s, t))
    assert {(s, t) for s, t in entries} == want
    assert len(entries) == 1  # 四列中只有 M00.SS 一次上穿进入甜点区


def test_warmup_and_late_listing():
    n = 120
    days = list(pd.bdate_range("2023-01-02", periods=n).date)
    t = np.arange(n)
    close = np.full((n, 2), np.nan)
    close[:, 0] = 10.0 * np.exp(0.008 * t)
    close[60:, 1] = 10.0 * np.exp(0.008 * (t[60:] - 60))  # M01 第 61 天才上市
    data = {
        "open": close.copy(), "high": close * 1.01, "low": close * 0.99,
        "close": close, "volume": np.full_like(close, 1e6), "amount": np.full_like(close, 1e7),
    }
    panel = Panel(dates=tuple(days), symbols=("M00.SS", "M01.SZ"), data=data,
                  provisional=np.zeros((n, 2), dtype=bool))
    entries, _ = _scan_all(panel, LogbiasZoneSignal({}))
    # M00：前 39 行（有效 bar < 40）零事件
    assert not any(s == "M00.SS" and t < 39 for s, t in entries)
    # M01：上市日起仍需满 40 根有效 bar（t≥99）
    assert not any(s == "M01.SZ" and t < 99 for s, t in entries)
    assert any(s == "M01.SZ" and t >= 99 for s, t in entries)


def test_determinism():
    panel, _ = _panel()
    a = _scan_all(panel, LogbiasZoneSignal({}))
    b = _scan_all(panel, LogbiasZoneSignal({}))
    assert a == b


def test_registered():
    from portfolio.slots import REGISTRY
    ensure_builtins()
    assert REGISTRY.has("logbias_zone@1", slot="signal")
