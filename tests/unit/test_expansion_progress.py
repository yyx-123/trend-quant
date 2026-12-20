import json

from scripts.expand_market_universe import ProgressReporter


def test_progress_file_contains_counts_rate_and_eta(tmp_path):
    path = tmp_path / "progress.json"
    reporter = ProgressReporter(path)
    reporter.start("raw_daily", 10, "test")
    reporter.update(5, current_symbol="600000.SS", success=5, rows=100, total=10)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["stage"] == "raw_daily"
    assert payload["completed"] == 5
    assert payload["remaining"] == 5
    assert payload["success"] == 5
    assert payload["rows_written"] == 100
    assert payload["rate_per_minute"] > 0
    assert payload["eta_minutes"] is not None
    reporter.finish("done")
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == "completed"


def test_progress_rate_uses_completed_symbols_not_callback_count(tmp_path):
    reporter = ProgressReporter(tmp_path / "progress.json")
    reporter.start("indicators", 1000)
    reporter.events = [(0.0, 0), (60.0, 100)]
    reporter.stage_started = 0.0
    reporter.state["completed"] = 100
    reporter._rates()
    assert reporter.state["rate_per_minute"] == 100
