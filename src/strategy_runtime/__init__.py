"""共享 Strategy Runtime 薄门面；不包含 Research 治理或 Production live 适配器。"""

from portfolio.registry import ModuleRegistry, fresh_registry
from portfolio.service import (
    get_engine_run,
    load_fills,
    load_nav,
    load_positions,
    resolve_experiment_config,
    run_backtest,
)
from portfolio.slots import register_builtin_modules
from portfolio.strategy import (
    StrategyConfig,
    StrategyConfigError,
    apply_diff,
    parse_strategy_yaml,
)

__all__ = [
    "ModuleRegistry", "StrategyConfig", "StrategyConfigError", "apply_diff",
    "fresh_registry", "get_engine_run", "load_fills", "load_nav", "load_positions",
    "parse_strategy_yaml", "register_builtin_modules", "resolve_experiment_config",
    "run_backtest",
]
