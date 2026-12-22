"""递归 AND/OR 信号条件树；不执行任意 Python，只组合注册模块。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np

from portfolio.registry import ModuleRegistry, ModuleSpec, REGISTRY, validate_params
from portfolio.slots.signal import SignalEvent

MAX_CONDITION_NODES = 64
MAX_CONDITION_DEPTH = 32


@dataclass(slots=True)
class ConditionLeaf:
    module: str
    params: dict
    scope: str = "symbol"
    instance: Any = field(default=None, repr=False)
    _events: list[SignalEvent] = field(default_factory=list, repr=False)


@dataclass(slots=True)
class ConditionNode:
    op: str
    children: list[ConditionNode | ConditionLeaf]


@dataclass(frozen=True, slots=True)
class ConditionResult:
    valid: bool
    kind: str
    event_date: date | None
    scope: str
    meta: dict = field(default_factory=dict)


def _required_history(instance, key: str) -> int:
    warmup = getattr(instance, "warmup", None)
    if warmup is not None:
        return int(warmup)
    name = key.split("@", 1)[0]
    if name == "ma_cross":
        return int(getattr(instance, "n", 1))
    if name == "channel_breakout":
        return max(int(instance.entry_n), int(instance.exit_n)) + 1
    if name == "high_52w":
        return int(instance.min_bars)
    if name == "abs_momentum":
        return int(instance.lookback) + 1
    return 1


def _unknown_reason(leaf: ConditionLeaf, ctx, symbol: str, kind: str) -> str | None:
    instance = leaf.instance
    custom = getattr(instance, "condition_valid", None)
    if callable(custom):
        verdict = custom(ctx, symbol, kind)
        if isinstance(verdict, str) and verdict:
            return verdict
        if verdict is False:
            return "module_reported_unknown"
    if not ctx.panel.has_symbol(symbol):
        return "symbol_not_in_panel"
    key = str(getattr(instance, "_registered_key", leaf.module))
    if hasattr(instance, "_series"):
        series = instance._series.get(symbol)
        required = 2 if key.startswith("trend_score_cross@") else 1
        if series is None or len(series[series.index <= ctx.date]) < required:
            return "production_indicator_unknown"
    if hasattr(instance, "_ready") and instance._ready is None:
        return "module_not_prepared"
    close = ctx.panel.series(symbol, "close")
    count = int(np.isfinite(close).sum())
    required = _required_history(instance, key)
    if count < required:
        return f"insufficient_history({count}<{required})"
    return None


def _leaf_result(leaf: ConditionLeaf, ctx, symbol: str, kind: str) -> ConditionResult:
    unknown = _unknown_reason(leaf, ctx, symbol, kind)
    base_meta = {"module": leaf.module, "params": dict(leaf.params)}
    if unknown:
        return ConditionResult(False, "none", None, "symbol", {
            **base_meta, "reason": unknown,
        })
    events = [
        event for event in leaf._events
        if event.symbol == symbol and event.kind == kind
    ]
    if not events:
        return ConditionResult(True, "none", None, "symbol", base_meta)
    event = min(events, key=lambda item: item.date)
    return ConditionResult(True, kind, event.date, "symbol", {
        **base_meta, "event": dict(event.meta),
    })


def evaluate_tree(node, ctx, symbol: str, kind: str) -> ConditionResult:
    """三值求值；所有子节点都已求值，禁止状态型叶子被逻辑短路。"""
    if kind not in ("entry", "exit"):
        raise ValueError(f"unsupported condition kind: {kind}")
    if isinstance(node, ConditionLeaf):
        if node.scope != "symbol":
            raise ValueError(f"unsupported condition scope: {node.scope}")
        return _leaf_result(node, ctx, symbol, kind)
    if not isinstance(node, ConditionNode) or node.op not in ("and", "or"):
        raise ValueError("condition node must be and/or")
    results = [evaluate_tree(child, ctx, symbol, kind) for child in node.children]
    child_meta = [dict(result.meta) for result in results]
    if node.op == "or":
        true_results = [r for r in results if r.valid and r.kind == kind]
        if true_results:
            dates = [r.event_date for r in true_results if r.event_date is not None]
            return ConditionResult(True, kind, min(dates) if dates else ctx.date, "symbol", {
                "op": "or", "true_branches": [dict(r.meta) for r in true_results],
                "children": child_meta,
            })
        unknown = [r for r in results if not r.valid]
        if unknown:
            return ConditionResult(False, "none", None, "symbol", {
                "op": "or", "reason": ";".join(str(r.meta.get("reason", "unknown")) for r in unknown),
                "children": child_meta,
            })
        return ConditionResult(True, "none", None, "symbol", {"op": "or", "children": child_meta})

    known_false = [r for r in results if r.valid and r.kind == "none"]
    if known_false:
        return ConditionResult(True, "none", None, "symbol", {
            "op": "and", "children": child_meta,
        })
    unknown = [r for r in results if not r.valid]
    if unknown:
        return ConditionResult(False, "none", None, "symbol", {
            "op": "and", "reason": ";".join(str(r.meta.get("reason", "unknown")) for r in unknown),
            "children": child_meta,
        })
    if all(r.kind == kind for r in results):
        dates = [r.event_date for r in results if r.event_date is not None]
        return ConditionResult(True, kind, max(dates) if dates else ctx.date, "symbol", {
            "op": "and", "true_branches": child_meta, "children": child_meta,
        })
    return ConditionResult(True, "none", None, "symbol", {"op": "and", "children": child_meta})


class _TreeParser:
    def __init__(self, registry: ModuleRegistry) -> None:
        self.registry = registry
        self.count = 0
        self.active: set[int] = set()
        self.leaves: list[ConditionLeaf] = []

    def parse(self, raw, depth=0):
        if not isinstance(raw, dict):
            raise ValueError("condition node/leaf must be a mapping")
        if depth > MAX_CONDITION_DEPTH:
            raise ValueError("condition tree depth limit exceeded")
        identity = id(raw)
        if identity in self.active:
            raise ValueError("condition tree cycle detected")
        self.count += 1
        if self.count > MAX_CONDITION_NODES:
            raise ValueError(f"condition tree node limit {MAX_CONDITION_NODES} exceeded")
        self.active.add(identity)
        try:
            if "op" in raw:
                if set(raw) - {"op", "children"}:
                    raise ValueError("condition node contains unknown fields")
                op = str(raw.get("op") or "").lower()
                children = raw.get("children")
                if op not in ("and", "or"):
                    raise ValueError(f"illegal condition op: {op!r}")
                if not isinstance(children, (list, tuple)) or not children:
                    raise ValueError("condition node children must be non-empty")
                return ConditionNode(op, [self.parse(c, depth + 1) for c in children])
            if set(raw) - {"module", "params", "scope"}:
                raise ValueError("condition leaf contains unknown fields")
            if "scope" not in raw:
                raise ValueError("condition leaf scope must be explicitly declared")
            scope = str(raw.get("scope") or "")
            if scope != "symbol":
                raise ValueError("condition_tree@1 supports scope=symbol only")
            ref = str(raw.get("module") or "").strip()
            if ref.split("@", 1)[0] in ("condition_tree", "any_of", "all_of"):
                raise ValueError("condition leaf must be a non-meta signal module")
            spec = self.registry.require(ref, slot="signal")
            if spec.slot != "signal":
                raise ValueError(f"condition leaf {ref} belongs to {spec.slot}")
            params, errors = validate_params(spec.params_schema, raw.get("params"))
            if errors:
                raise ValueError(f"condition leaf {ref}: {'; '.join(errors)}")
            instance = spec.factory(params)
            instance._registered_key = spec.key
            leaf = ConditionLeaf(ref, params, scope, instance)
            self.leaves.append(leaf)
            return leaf
        finally:
            self.active.remove(identity)


class ConditionTreeSignal:
    def __init__(self, params: dict, registry: ModuleRegistry = REGISTRY) -> None:
        params = params or {}
        if not params.get("entry_tree") and not params.get("exit_tree"):
            raise ValueError("condition_tree requires entry_tree and/or exit_tree")
        parser = _TreeParser(registry)
        self.entry_tree = parser.parse(params["entry_tree"]) if params.get("entry_tree") else None
        self.exit_tree = parser.parse(params["exit_tree"]) if params.get("exit_tree") else None
        self.leaves = parser.leaves

    @property
    def live_unsupported(self) -> list[str]:
        return [
            leaf.module for leaf in self.leaves
            if getattr(leaf.instance, "live_unsupported", False)
        ]

    def prepare(self, panel) -> None:
        for leaf in self.leaves:
            if hasattr(leaf.instance, "prepare"):
                leaf.instance.prepare(panel)

    def prepare_with_gateway(self, bound_gateway, symbols, start) -> None:
        for leaf in self.leaves:
            if hasattr(leaf.instance, "prepare_with_gateway"):
                leaf.instance.prepare_with_gateway(bound_gateway, symbols, start)

    def scan(self, ctx, members) -> list[SignalEvent]:
        # 每个叶子每天恰好扫描一次；求值阶段只读缓存结果。
        for leaf in self.leaves:
            leaf._events = list(leaf.instance.scan(ctx, members) or [])
        out: list[SignalEvent] = []
        for member in sorted(members, key=lambda item: item.symbol):
            for kind, tree in (("entry", self.entry_tree), ("exit", self.exit_tree)):
                if tree is None:
                    continue
                result = evaluate_tree(tree, ctx, member.symbol, kind)
                if result.valid and result.kind == kind:
                    event_date = result.event_date or ctx.date
                    out.append(SignalEvent(
                        symbol=member.symbol, kind=kind, date=event_date,
                        meta={"event_date": event_date.isoformat(), "condition_tree": result.meta},
                    ))
        return out


def register_condition_tree_modules(registry=REGISTRY) -> None:
    registry.register(ModuleSpec(
        slot="signal", name="condition_tree", version=1,
        factory=lambda p: ConditionTreeSignal(p, registry),
        params_schema={
            "entry_tree": {"type": "dict"},
            "exit_tree": {"type": "dict"},
        },
        description="entry_tree/exit_tree 递归 AND/OR 条件树（symbol scope）",
    ))
