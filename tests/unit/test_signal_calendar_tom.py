"""calendar_tom@1 行为钉子：自然月分组推导 entry/exit 日、参数语义、
末月跳过、未上市列抑制、确定性。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from portfolio.context import PanelView
from portfolio.slots import ensure_builtins
from portfolio.slots.signal import CalendarTomSignal
from gateway.panel import Panel

pytestmark = pytest.mark.unit


def _panel(n_days: int = 90, late_start_col: bool = False) -> Panel:
    days = list(pd.bdate_range("2023-01-02", periods=n_days).date)
    close = np.full((n_days, 2), 10.0)
    if late_start_col:
        close[:22, 1] = np.nan  # M01.SZ 二月才"上市"
    data = {
        "open": close.copy(), "high": close * 1.01, "low": close * 0.99,
        "close": close, "volume": np.full_like(close, 1e6), "amount": np.full_like(close, 1e7),
    }
    return Panel(dates=tuple(days), symbols=("M00.SS", "M01.SZ"), data=data,
                 provisional=np.zeros((n_days, 2), dtype=bool))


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
            (entries if ev.kind == "entry" else exits).append((ev.symbol, ev.date))
    return entries, exits


def test_entry_exit_dates_match_calendar():
    panel = _panel()  # 2023-01-02 ~ 2023-05-12（工作日）
    entries, exits = _scan_all(panel, CalendarTomSignal({}))
    # 1月末日=01-31 → entry 01-30 收盘；2月前3个交易日 02-01/02/03 → exit 02-03
    assert ("M00.SS", date(2023, 1, 30)) in entries
    assert ("M00.SS", date(2023, 2, 3)) in exits
    # 2月末日=02-28 → entry 02-27；3月前3日 → exit 03-03
    assert ("M00.SS", date(2023, 2, 27)) in entries
    assert ("M00.SS", date(2023, 3, 3)) in exits
    # 结构数 = 完整月数（1/2/3/4 月，末月 5 月无下月数据 → 跳过）；
    # 2 个 symbol → 事件数 ×2
    assert len(entries) == 8
    assert len(exits) == 8


def test_days_end_two_moves_entry_one_day_earlier():
    panel = _panel()
    entries, _ = _scan_all(panel, CalendarTomSignal({"days_end": 2}))
    # 持有月末 2 天 → entry 提前到倒数第 3 个交易日（01-27）
    assert ("M00.SS", date(2023, 1, 27)) in entries


def test_final_month_without_next_month_is_skipped():
    panel = _panel()  # 面板止于 2023-05-12：1~4 月结构完整，5 月无下月数据
    _, exits = _scan_all(panel, CalendarTomSignal({}))
    # 最后一个 exit = 4月结构的 exit（5月前3个交易日）；5月自身无结构
    assert max(d for _s, d in exits) == date(2023, 5, 3)
    assert len(exits) == 8  # 4 个完整结构 × 2 symbol


def test_late_listing_column_suppressed_until_data():
    panel = _panel(late_start_col=True)
    entries, _ = _scan_all(panel, CalendarTomSignal({}))
    jan = [d for s, d in entries if s == "M01.SZ" and d < date(2023, 2, 1)]
    assert jan == []  # 1月该列无数据 → 不发事件
    assert any(s == "M01.SZ" and d == date(2023, 2, 27) for s, d in entries)


def test_deterministic():
    panel = _panel()
    a = _scan_all(panel, CalendarTomSignal({}))
    b = _scan_all(panel, CalendarTomSignal({}))
    assert a == b


def test_registered_as_signal_module():
    from portfolio.registry import fresh_registry
    from portfolio.slots import register_builtin_modules
    reg = fresh_registry()
    register_builtin_modules(reg)
    assert reg.has("calendar_tom@1", slot="signal")
    ensure_builtins()
