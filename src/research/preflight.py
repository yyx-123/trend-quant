"""研究入口的跨槽 preflight；本模块只校验授权，不改策略形状。"""

from __future__ import annotations

from research.errors import ResearchError

UNIVERSE_PROVENANCES = frozenset({
    "system_tradability", "user_explicit", "benchmark_definition",
    "protocol_frozen", "research_hypothesis", "legacy_replay",
})


def _custom_leaf(module: str, params: dict) -> bool:
    name = str(module or "").split("@", 1)[0]
    params = params or {}
    if name == "static_list":
        return True
    if name == "category_filter":
        return bool(params.get("levels"))
    if name == "liquidity_filter":
        return params.get("top_n") is not None
    return False


def _protocol_authorization(protocol_cell) -> tuple[str, str]:
    if not protocol_cell:
        return "", ""
    dimensions = protocol_cell.get("dimensions") or {}
    return (
        str(dimensions.get("universe_provenance") or ""),
        str(dimensions.get("universe_reason") or "").strip(),
    )


def validate_universe_binding(
    module: str, params: dict, *, protocol_cell=None,
) -> None:
    """拒绝 Agent 未留痕的自定义缩池；纯策略 parse 不调用本授权层。"""
    params = params or {}
    name = str(module or "").split("@", 1)[0]
    if name in ("any_of", "all_of"):
        members = params.get("members") or []
        custom = any(
            _custom_leaf(
                item.get("module") if isinstance(item, dict) else item,
                (item.get("params") if isinstance(item, dict) else None) or {},
            )
            for item in members
        )
    else:
        custom = _custom_leaf(module, params)
    if not custom:
        return

    provenance = str(params.get("provenance") or "")
    reason = str(params.get("reason") or "").strip()
    protocol_provenance, protocol_reason = _protocol_authorization(protocol_cell)
    provenance = provenance or protocol_provenance
    reason = reason or protocol_reason
    if provenance not in UNIVERSE_PROVENANCES:
        raise ResearchError(
            "custom universe filter requires explicit provenance; "
            "Agent implicit narrowing is forbidden"
        )
    if not reason:
        raise ResearchError("custom universe filter requires a non-empty reason")
    if provenance in ("protocol_frozen", "research_hypothesis") and not protocol_cell:
        raise ResearchError(
            f"universe provenance {provenance} requires a current immutable protocol cell"
        )


def validate_experiment_universe(spec: dict, *, protocol_cell=None) -> None:
    """校验 portfolio_backtest diff 中实际生效的 universe 绑定。"""
    diff = (spec or {}).get("diff") or []
    if isinstance(diff, dict):
        diff = [diff]
    for item in diff:
        if not isinstance(item, dict) or item.get("slot") != "universe":
            continue
        to = item.get("to")
        params = item.get("params")
        if isinstance(to, dict):
            params = to.get("params") or params
            to = to.get("module")
        if to in (None, "", "none"):
            continue
        params = dict(params or {})
        if spec.get("universe_provenance"):
            params["provenance"] = spec.get("universe_provenance")
            params["reason"] = spec.get("universe_reason")
        validate_universe_binding(
            str(to), params, protocol_cell=protocol_cell
        )


def validate_resolved_config(config, *, spec=None, protocol_cell=None, check_universe=True) -> None:
    from portfolio.strategy import validate_strategy_preflight

    metadata = validate_strategy_preflight(config)
    if not check_universe:
        return metadata
    binding = config.slots.get("universe")
    if binding is None or binding.module is None:
        return metadata
    params = dict(binding.params)
    if (spec or {}).get("universe_provenance"):
        params["provenance"] = spec["universe_provenance"]
        params["reason"] = spec.get("universe_reason")
    validate_universe_binding(binding.module, params, protocol_cell=protocol_cell)
    return metadata
