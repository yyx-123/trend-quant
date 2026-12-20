from datetime import date

import pandas as pd

from core import jobs
from data.storage.db import Database
from services.market_expansion import activate_market_universe, normalize_symbol_groups, select_etf_symbols, sync_market_universe


def test_normalize_symbol_groups_excludes_bj_and_deduplicates_overlap():
    groups = normalize_symbol_groups(
        current_stocks=["600000.SH", "920001.BJ", "000001.SZ"],
        expired_stocks=["600000.SH", "600145.SH"],
        etfs=["510300.SH", "159915.SZ"],
    )
    assert groups.current_stocks == {"600000.SS", "000001.SZ"}
    assert groups.expired_stocks == {"600145.SS"}
    assert groups.etfs == {"510300.SS", "159915.SZ"}


def test_universe_sync_preserves_existing_enabled_and_disables_new(tmp_path):
    class FakeClient:
        class universes:
            @staticmethod
            def get(uid):
                return {"symbols": {
                    "CN_Equity_A": ["600000.SH", "920001.BJ"],
                    "CN_Equity_A_Expired": ["600145.SH"],
                    "CN_ETF": ["510300.SH"],
                }[uid]}

        class instruments:
            @staticmethod
            def batch(symbols):
                return [
                    {"symbol": symbol, "name": f"name-{symbol}", "ext": {"listing_date": "2020-01-01"}}
                    for symbol in symbols
                ]

    db = Database(tmp_path / "sync.db", schema_profile="production")
    db.save_instrument_metadata([{"symbol": "600000.SS", "name": "old", "asset_type": "stock", "enabled": 1}])
    report = sync_market_universe(client=FakeClient(), db=db, output_path=tmp_path / "manifest.json")
    rows = {row["symbol"]: row for row in db.list_instrument_metadata()}
    assert report["counts"]["current_stocks_hs"] == 1
    assert rows["600000.SS"]["enabled"] == 1
    assert rows["600145.SS"]["enabled"] == 0
    assert rows["600145.SS"]["list_status"] == "D"
    assert rows["510300.SS"]["enabled"] == 0
    assert "920001.BJ" not in rows


def test_new_instruments_stay_disabled_until_history_is_activated(tmp_path):
    db = Database(tmp_path / "market.db", schema_profile="production")
    db.save_instrument_metadata([
        {"symbol": "600000.SS", "name": "old", "asset_type": "stock", "enabled": 1},
    ])
    db.save_instrument_metadata([
        {"symbol": "600000.SS", "name": "new-name", "asset_type": "stock", "enabled": 1, "list_status": "L"},
        {"symbol": "600145.SS", "name": "delisted", "asset_type": "stock", "enabled": 0, "list_status": "D"},
    ])
    rows = {r["symbol"]: r for r in db.list_instrument_metadata()}
    assert rows["600000.SS"]["enabled"] == 1
    assert rows["600000.SS"]["name"] == "new-name"
    assert rows["600145.SS"]["enabled"] == 0
    assert rows["600145.SS"]["list_status"] == "D"


def test_daily_pool_excludes_delisted_but_keeps_current(monkeypatch, tmp_path):
    db = Database(tmp_path / "market.db", schema_profile="production")
    db.save_instrument_metadata([
        {"symbol": "600000.SS", "asset_type": "stock", "enabled": 1, "list_status": "L"},
        {"symbol": "600145.SS", "asset_type": "stock", "enabled": 1, "list_status": "D"},
    ])
    monkeypatch.setattr("data.storage.db.get_db", lambda: db)
    monkeypatch.setattr(jobs, "benchmark_market_symbols", lambda: [])
    assert jobs._pool_symbols() == ["600000.SS"]


def test_etf_screen_preserves_existing_and_filters_new_by_liquidity():
    records = [
        {"symbol": "EXISTING.SS", "enabled": 1, "start_date": "2020-01-01"},
        {"symbol": "LIQUID.SZ", "enabled": 0, "start_date": "2020-01-01"},
        {"symbol": "ILLIQUID.SZ", "enabled": 0, "start_date": "2020-01-01"},
        {"symbol": "YOUNG.SZ", "enabled": 0, "start_date": "2026-12-01"},
    ]
    history = {
        "LIQUID.SZ": pd.DataFrame({"time": pd.date_range("2026-11-20", periods=20), "amount": [60_000_000] * 20}),
        "ILLIQUID.SZ": pd.DataFrame({"time": pd.date_range("2026-11-20", periods=20), "amount": [1_000_000] * 20}),
        "YOUNG.SZ": pd.DataFrame({"time": pd.date_range("2026-11-20", periods=20), "amount": [100_000_000] * 20}),
    }
    selected, report = select_etf_symbols(records, history, as_of=date(2026, 12, 18))
    assert selected == {"EXISTING.SS", "LIQUID.SZ"}
    reasons = {r["symbol"]: r["reason"] for r in report}
    assert reasons["ILLIQUID.SZ"] == "amount20_below_threshold"
    assert reasons["YOUNG.SZ"] == "listing_age_below_threshold"


def test_activation_requires_backfill_and_preserves_existing_enabled(tmp_path):
    db = Database(tmp_path / "activate.db", schema_profile="production")
    records = [
        {"symbol": "CURRENT.SS", "asset_type": "stock", "list_status": "L", "enabled": 0},
        {"symbol": "DELISTED.SS", "asset_type": "stock", "list_status": "D", "enabled": 0},
        {"symbol": "OLD_DELISTED.SS", "asset_type": "stock", "list_status": "D", "enabled": 0},
        {"symbol": "ETF_SELECTED.SS", "asset_type": "etf", "list_status": "L", "enabled": 0},
        {"symbol": "ETF_SKIPPED.SS", "asset_type": "etf", "list_status": "L", "enabled": 0},
        {"symbol": "EXISTING.SS", "asset_type": "etf", "list_status": "L", "enabled": 1},
    ]
    db.save_instrument_metadata(records)
    for row in records:
        day = "2010-12-30" if row["symbol"] == "OLD_DELISTED.SS" else ("2015-01-05" if row["symbol"] == "DELISTED.SS" else "2026-12-18")
        db.save_market_data(row["symbol"], pd.DataFrame([{"time": day, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1, "amount": 1}]), price_mode="raw")
    result = activate_market_universe(db=db, selected_etfs={"ETF_SELECTED.SS"}, backfilled_symbols={row["symbol"] for row in records})
    enabled = {row["symbol"]: row["enabled"] for row in db.list_instrument_metadata()}
    assert enabled == {"CURRENT.SS": 1, "DELISTED.SS": 1, "OLD_DELISTED.SS": 0, "ETF_SELECTED.SS": 1, "ETF_SKIPPED.SS": 0, "EXISTING.SS": 1}
    assert result["activated_total"] == 4
