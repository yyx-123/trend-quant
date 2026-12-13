"""coverage 纯投影与 bounded 门槛的单元测试。"""

from __future__ import annotations

import json

import pytest

from research.coverage import bounded_coverage_ok, experiment_footprint

pytestmark = pytest.mark.unit


def _exp(
    *,
    status: str = "verdicted",
    final_spec: dict | None = None,
    reproduction: int = 0,
) -> dict:
    spec = final_spec or {
        "base": "base-v1@1",
        "diff": [{"slot": "signal", "from": "a@1", "to": "b@1"}],
        "window": ["2020-01-01", "2024-12-31"],
    }
    return {
        "id": "E0001",
        "topic_id": "T001",
        "evaluation_module": "portfolio_backtest@1",
        "spec_json": json.dumps(spec),
        "status": status,
        "parent_experiment_id": "E0000",
        "is_reproduction": reproduction,
    }


def _verdict(final: str | None) -> dict:
    return {
        "id": "V00001",
        "suggested_verdict": final,
        "final_verdict": final,
        "baseline_json": "{}",
        "evidence_json": '{"delta_sharpe": 0.1}',
        "warnings_json": "[]",
        "report_json": "{}",
    }


def test_backtest_footprint_does_not_resolve_base_universe() -> None:
    run = {"id": "R00001", "window_kind": "sample", "holdout_touched": 0}
    footprint = experiment_footprint(
        _exp(), runs=[run], verdict=_verdict("rejected")
    )

    assert footprint["window"] == ["2020-01-01", "2024-12-31"]
    assert footprint["base"] == "base-v1@1"
    assert footprint["diff"][0]["slot"] == "signal"
    assert footprint["universe"] == "unresolved_base"
    assert footprint["parent_experiment_id"] == "E0000"
    assert footprint["role"] == "unplanned"
    assert footprint["family_key"] is None
    assert footprint["actual_runs"] == [run]
    assert footprint["verdict"]["evidence"] == {"delta_sharpe": 0.1}
    assert footprint["execution_coverage"] == "completed"
    assert footprint["evidence_verdict"] == "rejected"
    assert footprint["evidence_sufficient"] is True
    assert footprint["new_coverage"] is True


def test_backtest_footprint_returns_only_explicit_universe_diff() -> None:
    universe_diff = {
        "slot": "universe",
        "from": "old@1",
        "to": "static_list@1",
        "params": {"symbols": ["510300.SS"]},
    }
    footprint = experiment_footprint(
        _exp(final_spec={"base": "base-v1@1", "diff": [universe_diff]}),
        link={
            "protocol_cell_id": "C-UNIVERSE",
            "family_key": "signal-family",
            "role": "horizontal",
        },
    )

    assert footprint["universe"] == universe_diff
    assert footprint["protocol_cell_id"] == "C-UNIVERSE"
    assert footprint["family_key"] == "signal-family"
    assert footprint["role"] == "horizontal"


def test_non_backtest_footprint_uses_spec_universe() -> None:
    exp = _exp(final_spec={"universe": ["510300.SS"], "window": None})
    exp["evaluation_module"] = "event_study@1"
    footprint = experiment_footprint(exp)
    assert footprint["universe"] == ["510300.SS"]
    assert footprint["base"] is None
    assert footprint["diff"] is None


@pytest.mark.parametrize(
    ("final", "sufficient"),
    [("confirmed", True), ("rejected", True), ("inconclusive", False)],
)
def test_verdicted_execution_is_separate_from_evidence(
    final: str, sufficient: bool
) -> None:
    footprint = experiment_footprint(_exp(), verdict=_verdict(final))
    assert footprint["execution_coverage"] == "completed"
    assert footprint["evidence_verdict"] == final
    assert footprint["evidence_sufficient"] is sufficient
    assert footprint["new_coverage"] is True


@pytest.mark.parametrize(
    ("status", "execution"),
    [
        ("failed", "failed"),
        ("rejected_intake", "rejected_intake"),
        ("proposed", "pending"),
        ("queued", "pending"),
        ("running", "pending"),
        ("evaluating", "pending"),
    ],
)
def test_incomplete_execution_never_counts_as_completed(
    status: str, execution: str
) -> None:
    footprint = experiment_footprint(_exp(status=status))
    assert footprint["execution_coverage"] == execution
    assert footprint["evidence_verdict"] is None
    assert footprint["evidence_sufficient"] is None
    assert footprint["new_coverage"] is False


def test_reproduction_executes_but_adds_no_new_coverage() -> None:
    footprint = experiment_footprint(
        _exp(reproduction=1), verdict=_verdict("confirmed")
    )
    assert footprint["execution_coverage"] == "completed"
    assert footprint["is_reproduction"] is True
    assert footprint["new_coverage"] is False


def test_bounded_accepts_verdicted_rejected_inconclusive_or_skip() -> None:
    coverage = {
        "experiments": [
            {"experiment_id": "E-R", "status": "verdicted", "is_reproduction": 0},
            {"experiment_id": "E-I", "status": "verdicted", "is_reproduction": 0},
        ],
        "planned_cells": [
            {"required": 1, "experiment_ids": ["E-R"], "skip_reason": ""},
            {"required": 1, "experiment_ids": ["E-I"], "skip_reason": ""},
            {"required": 1, "experiment_ids": [], "skip_reason": "数据不可用"},
            {"required": 0, "experiment_ids": [], "skip_reason": ""},
        ],
    }
    assert bounded_coverage_ok(coverage) is True


def test_bounded_rejects_reproduction_only_failed_or_blank_skip() -> None:
    base = {
        "experiments": [
            {"experiment_id": "E-REPRO", "status": "verdicted", "is_reproduction": 1},
            {"experiment_id": "E-FAILED", "status": "failed", "is_reproduction": 0},
        ],
        "planned_cells": [
            {"required": 1, "experiment_ids": ["E-REPRO"], "skip_reason": ""}
        ],
    }
    assert bounded_coverage_ok(base) is False
    base["planned_cells"] = [
        {"required": 1, "experiment_ids": ["E-FAILED"], "skip_reason": "   "}
    ]
    assert bounded_coverage_ok(base) is False


def test_unplanned_coverage_has_no_required_cells_to_block() -> None:
    assert bounded_coverage_ok({"experiments": [], "planned_cells": []}) is True
