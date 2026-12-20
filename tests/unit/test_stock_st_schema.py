import pytest

from data.storage.db import Database


@pytest.mark.parametrize("profile", ["legacy", "production", "market_snapshot"])
def test_stock_st_daily_is_created_for_market_profiles(tmp_path, profile):
    db = Database(tmp_path / f"{profile}.db", schema_profile=profile)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='stock_st_daily'"
        ).fetchone()
    assert row is not None
    assert "PRIMARY KEY (symbol, trade_date)" in row["sql"]


def test_stock_st_daily_uses_symbol_and_trade_date_as_unique_key(tmp_path):
    db = Database(tmp_path / "st.db", schema_profile="production")
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO stock_st_daily(symbol, trade_date) VALUES ('600145.SS', '2021-04-01')"
        )
    with pytest.raises(Exception, match="UNIQUE constraint failed"):
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO stock_st_daily(symbol, trade_date) VALUES ('600145.SS', '2021-04-01')"
            )


def test_research_ledger_does_not_own_market_st_table(tmp_path):
    db = Database(tmp_path / "research.db", schema_profile="research")
    with db.connect() as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='stock_st_daily'"
        ).fetchone()
    assert row is None
