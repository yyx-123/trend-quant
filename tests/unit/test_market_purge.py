import pandas as pd

from data.storage.db import Database
from services.market_expansion import purge_unmaintained_instruments, sync_market_universe


def _bar(day="2026-12-18"):
    return pd.DataFrame([{"time": day, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1, "amount": 1}])


def test_purge_is_dry_run_safe_and_exclusions_prevent_resurrection(tmp_path):
    db = Database(tmp_path / "purge.db", schema_profile="production")
    db.save_instrument_metadata([
        {"symbol": "159001.SZ", "asset_type": "etf", "enabled": 0, "source": "tickflow_universe_expansion"},
        {"symbol": "510300.SS", "asset_type": "etf", "enabled": 1, "source": "tickflow_universe_expansion"},
        {"symbol": "600145.SS", "asset_type": "stock", "list_status": "D", "enabled": 0},
        {"symbol": "300104.SZ", "asset_type": "stock", "list_status": "D", "enabled": 1},
        {"symbol": "301639.SZ", "asset_type": "stock", "list_status": "L", "enabled": 0, "start_date": "1970-01-01"},
        {"symbol": "600000.SS", "asset_type": "stock", "list_status": "L", "enabled": 1},
    ])
    db.save_market_data("510300.SS", _bar(), price_mode="raw")
    db.save_market_data("300104.SZ", _bar("2020-07-20"), price_mode="raw")
    db.save_market_data("551030.SS", _bar(), price_mode="raw")

    preview = purge_unmaintained_instruments(db=db, dry_run=True, report_path=tmp_path / "preview.json")
    assert preview["groups"]["disabled_etf_without_history"] == 1
    assert preview["groups"]["expired_stock_without_history"] == 1
    assert preview["groups"]["special_symbols"] == 2
    assert db.get_instrument_metadata("159001.SZ") is not None

    result = purge_unmaintained_instruments(db=db, dry_run=False, report_path=tmp_path / "applied.json")
    assert result["deleted_metadata"] == 3
    assert db.get_instrument_metadata("159001.SZ") is None
    assert db.get_instrument_metadata("301639.SZ") is None
    assert db.get_instrument_metadata("600145.SS") is None
    assert db.get_instrument_metadata("510300.SS") is not None
    assert db.get_instrument_metadata("600000.SS") is not None
    assert db.load_market_data("551030.SS", price_mode="raw").empty

    class FakeClient:
        class universes:
            @staticmethod
            def get(uid):
                return {"symbols": {
                    "CN_Equity_A": ["600000.SH", "301639.SZ"],
                    "CN_Equity_A_Expired": ["600145.SH", "300104.SZ"],
                    "CN_ETF": ["159001.SZ", "510300.SH"],
                }[uid]}

        class instruments:
            @staticmethod
            def batch(symbols):
                return [{"symbol": s, "name": s, "ext": {"listing_date": "2020-01-01"}} for s in symbols]

    sync_market_universe(client=FakeClient(), db=db, output_path=tmp_path / "resync.json")
    symbols = {row["symbol"] for row in db.list_instrument_metadata()}
    assert "159001.SZ" not in symbols
    assert "301639.SZ" not in symbols
    assert "600145.SS" not in symbols
    assert "510300.SS" in symbols
    assert "300104.SZ" in symbols
    assert "600000.SS" in symbols
