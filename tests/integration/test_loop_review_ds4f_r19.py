"""Round 19 修复钉子。

- R19A-F1：离线 backfill 脚本对 `sqlite3.Row` 调 `.get()` → 一遇待回填格子即崩
  （R18 修复引入的回归，修复前可正常运行）→ 本钉子端到端跑一次真实 backfill。
- R19A-F2：plateau 判据曾一刀切成 unknown → 单参数实验的"非孤峰"条件永不阻断
  （假安全）→ 收敛为"保留阻断力 + 标注低置信"（钉子在 r18/critical_paths 文件）。
"""

from __future__ import annotations

from typing import ClassVar


def test_all_of_exit_requires_all_legs():
    """R19B-F2：`all_of` 的离场必须是"全部子模块同时成立"（§5.2.8），不是任一。"""
    from datetime import date as _date

    from portfolio.registry import fresh_registry
    from portfolio.slots import register_builtin_modules
    from portfolio.slots.execution import AllOfSignal
    from portfolio.slots.signal import SignalEvent

    reg = fresh_registry()
    register_builtin_modules(reg)

    class _Leg:
        def __init__(self, exits):
            self._exits = exits
            self._registered_key = "leg"

        def prepare(self, panel):
            return None

        def scan(self, ctx, members):
            return [SignalEvent(symbol=s, kind="exit", date=ctx.date, meta={})
                    for s in self._exits]

    class _Ctx:
        date = _date(2024, 3, 15)

    combo = AllOfSignal({"members": [{"module": "macd_cross@1"}]}, reg)
    combo._subs = [(_Leg(["A.SS"]), "l1"), (_Leg(["B.SS"]), "l2")]
    out = [e for e in combo.scan(_Ctx(), []) if e.kind == "exit"]
    assert out == [], "只有单腿确认时 all_of 不得离场（此前实现取并集 → 会离场）"
    combo._subs = [(_Leg(["A.SS"]), "l1"), (_Leg(["A.SS"]), "l2")]
    out2 = [e for e in combo.scan(_Ctx(), []) if e.kind == "exit"]
    assert [e.symbol for e in out2] == ["A.SS"], "两腿同时确认才离场"


def test_buffered_rotation_respects_action_gate():
    """R19B-F3：轮换必须受 action_gate 门控（§5.11 缺口① 覆盖 新开仓/轮换/再平衡）。"""
    from datetime import date as _date

    from portfolio.slots.execution import BufferedRotationExecution

    mod = BufferedRotationExecution({"action_gate": {"freq": "monthly"}, "max_swaps": 1, "buffer": 0.0})

    class _Panel:
        dates = (_date(2024, 3, 14), _date(2024, 3, 15))
        upto = 1  # 前一根 03-14 与本根 03-15 同月 → monthly 门关闭

    class _GateCtx:
        date = _date(2024, 3, 15)
        panel = _Panel()
        account = type("A", (), {"equity": lambda self: 1_000_000.0})()
        params: ClassVar[dict] = {"_members_count": 2}

    ctx = _GateCtx()
    # 候选动量高于持仓 → 若门控缺失就会真的产生轮换卖出（否则钉子对门控不敏感）
    mod._momentum = lambda c, s: 2.0 if s == "B.SS" else 1.0  # type: ignore[assignment]
    assert mod.allows_action(ctx) is False, "非月首日门必须关闭"
    out = mod.rotation_policy(ctx, [type("E", (), {"symbol": "B.SS"})()], ["A.SS"])
    assert out == [], "门关闭时不得轮换（此前不查门 → 月中也会卖出）"


def test_heat_cap_ex_post_warning_is_honest():
    """R19B-F1：事后 heat 越线必须如实告警（cap 只是准入时刻的卡控）。"""
    from portfolio.backtester import heat_cap_ex_post_warning

    flat = [{"date": "2024-01-02", "equity": 100_000.0, "heat": 3_000.0}]
    assert heat_cap_ex_post_warning(flat, 0.06) is None
    over = flat + [{"date": "2024-01-03", "equity": 100_000.0, "heat": 24_910.0}]
    msg = heat_cap_ex_post_warning(over, 0.06)
    assert msg is not None and msg.startswith("heat_cap_exceeded(事后口径)")
    assert "1/2 个可比日结" in msg and "4.15×cap" in msg
    assert "不要把该 run 的敞口读作受 cap 约束" in msg
    # 分母只算可比行（heat 有值且 equity>0）——R20A backlog
    with_none = over + [{"date": "2024-01-04", "equity": 100_000.0, "heat": None},
                        {"date": "2024-01-05", "equity": 0.0, "heat": 1.0}]
    assert "1/2 个可比日结" in heat_cap_ex_post_warning(with_none, 0.06)


def test_heat_cap_reads_declared_param_name():
    """R20A-F1：cap 必须读**声明参数** `max_heat_pct`（读 "cap" 是死分支且写出错误数字）。

    实测：配置 `max_heat_pct: 0.12` 时旧实现仍写"cap=6.00%、111/242 天、5.35×cap"，
    按该 run 真实 cap 复算应为 50/242、2.68×cap。
    """
    from portfolio.backtester import heat_cap_of
    from portfolio.registry import REGISTRY
    from portfolio.slots import ensure_builtins
    from portfolio.strategy import parse_strategy_yaml

    ensure_builtins()
    yaml_text = """name: t
universe: {module: category_filter@1}
signal: {module: macd_cross@1}
rank: {module: by_freshness@1}
sizing: {module: all_in@1}
portfolio_risk: [{module: "heat_cap@1", params: {max_heat_pct: 0.12}}]
position_risk: {module: hard_stop@1}
execution: {module: tail_session@1}
"""
    cfg = parse_strategy_yaml(yaml_text, REGISTRY)
    assert heat_cap_of(cfg) == 0.12
    assert heat_cap_of(parse_strategy_yaml(
        yaml_text.replace(
            'portfolio_risk: [{module: "heat_cap@1", params: {max_heat_pct: 0.12}}]',
            "portfolio_risk: []"), REGISTRY)) == 0.06
