"""回测器网关预加载钩子：信号以外的单模块槽（如 rank）同样可预加载。"""

from __future__ import annotations

from portfolio.backtester import prepare_gateway_modules


class _Hooked:
    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[tuple] = []

    def prepare_with_gateway(self, bound_gateway, symbols, since) -> None:
        self.calls.append((self.name, bound_gateway, list(symbols), since))


class _Plain:
    pass


def test_prepare_gateway_modules_calls_hook_for_every_single_module_slot():
    bound = object()
    signal, rank, gate = _Hooked("signal"), _Hooked("rank"), _Hooked("gate")
    modules = {
        "universe": _Plain(), "signal": signal, "rank": rank, "sizing": None,
        "portfolio_risk": [("spec", gate)],
    }
    prepared = prepare_gateway_modules(modules, bound, ["AAA001.SS", "BBB002.SZ"], "2020-01-01")
    assert prepared == ["signal", "rank"]
    assert [(call[0], call[3]) for call in signal.calls + rank.calls] == [
        ("signal", "2020-01-01"), ("rank", "2020-01-01"),
    ]
    assert signal.calls[0][1] is bound
    assert signal.calls[0][2] == ["AAA001.SS", "BBB002.SZ"]
    assert gate.calls == [], "portfolio_risk 列表里的模块不走单模块钩子"


def test_prepare_gateway_modules_without_any_hook_is_a_no_op():
    assert prepare_gateway_modules({"signal": _Plain(), "rank": None}, object(), ["X"], None) == []
