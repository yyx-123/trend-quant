"""Strategy Runtime 单一实现与依赖边界。"""

import os
import subprocess
import sys
from pathlib import Path

import strategy_runtime as runtime
from portfolio import service

ROOT = Path(__file__).resolve().parents[2]


def test_runtime_reexports_canonical_service_without_copying_engine():
    assert runtime.run_backtest is service.run_backtest
    assert runtime.resolve_experiment_config is service.resolve_experiment_config


def test_runtime_does_not_import_research_or_live_adapter():
    code = (
        "import sys, strategy_runtime; "
        "print(any(m == 'research' or m.startswith('research.') for m in sys.modules)); "
        "print('portfolio.live' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["False", "False"]
