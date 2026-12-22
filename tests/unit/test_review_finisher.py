"""Focused regression tests for the remaining review findings.

Every database and every market bar is synthetic and isolated under tmp_path.
No formal experiment, production database, or holdout window is used.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, time
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from data.storage.db import Database
from engine.models import ExitOrderIntent
from engine.store import EngineStore
from gateway.service import Gateway
from portfolio import library
from portfolio.backtester import BacktestError, run_backtest, select_entries
from portfolio.live import compare_list_revisions, generate_daily_list
from portfolio.registry import ModuleSpec, fresh_registry
from portfolio.reports import pair_round_trips
from portfolio.slots import register_builtin_modules
from portfolio.slots.portfolio_risk import PortfolioExitDecision
from portfolio.slots.rank import ByMomentumRank
from portfolio.slots.signal import SignalEvent
from portfolio.slots.universe import CategoryFilterUniverse
from portfolio.strategy import parse_strategy_config, score_execution_preflight, validate_strategy_preflight
from research.api import ResearchService
from research.evidence_service import EvidenceService

pytestmark = pytest.mark.unit


class DatedLiquidation:
    """Exit every real holding on one date, including non-universe holdings."""

    def __init__(self, params):
        self.exit_date = str(params["exit_date"])

    def admit(self, ctx, intents, pending_exits):
        return intents

    def evaluate_exits(self, ctx):
        if ctx.date.isoformat() != self.exit_date:
            return PortfolioExitDecision()
        return PortfolioExitDecision(
            exits=[
                ExitOrderIntent(
                    symbol=symbol, decision_date=ctx.date, fill_mode="tail",
                    source="portfolio", reason="review_exit_all",
                )
                for symbol in sorted(ctx.account.positions)
            ],
            halt_new=True, reason="review_exit_all",
        )


@pytest.fixture
def registry():
    reg = fresh_registry()
    register_builtin_modules(reg)
    reg.register(ModuleSpec(
        slot="portfolio_risk", name="review_dated_liquidation", version=1,
        factory=DatedLiquidation,
        params_schema={"exit_date": {"type": "string", "required": True}},
    ))
    return reg


def _write_bars(db, symbol, days, closes, **metadata):
    days = pd.DatetimeIndex(days)
    closes = np.asarray(closes, dtype=float)
    assert len(days) == len(closes) and np.isfinite(closes).all()
    frame = pd.DataFrame({
        "time": days, "open": closes, "high": closes, "low": closes,
        "close": closes, "volume": np.full(len(days), 1_000_000),
        "amount": closes * 1_000_000,
    })
    for mode in ("qfq", "raw"):
        db.save_market_data(symbol, frame, price_mode=mode)
    row = {
        "symbol": symbol, "name": symbol, "enabled": 1, "asset_type": "stock",
        "category_l1": "review", "category_l2": "review", "list_status": "L",
        "start_date": "2019-01-01", "known_at": "2019-01-01 00:00:00",
    }
    row.update(metadata)
    db.save_instrument_metadata([row])


def _config(registry, symbols, *, gates=None, slots=1, execution="tail_session@1"):
    execution_params = {}
    if execution == "tail_session@1":
        execution_params = {"slippage_base": 0.0, "slippage_tail": 0.0}
    return parse_strategy_config({
        "name": "review-finisher",
        "universe": {"module": "static_list@1", "params": {"symbols": list(symbols)}},
        "signal": {"module": "always_entry@1", "params": {}},
        "rank": {"module": "by_freshness@1", "params": {}},
        "sizing": {"module": "fixed_slots@1", "params": {"slots": slots}},
        "portfolio_risk": list(gates or []),
        "position_risk": {"module": "none@1", "params": {}},
        "execution": {"module": execution, "params": execution_params},
    }, registry)


def _dated_gate(day):
    return {
        "module": "review_dated_liquidation@1",
        "params": {"exit_date": pd.Timestamp(day).date().isoformat()},
    }


def _seed_live(db, config, strategy_id):
    library.ensure_strategy(db, strategy_id)
    version = library.add_version(db, strategy_id, config)
    user = db.create_user(f"{strategy_id}-user", "pass12345")
    return version, user


def _as_of(day):
    return datetime.combine(pd.Timestamp(day).date(), time(15, 30))


def test_live_executable_but_unfilled_user_sell_is_pending_next_day(test_db, registry):
    days = pd.bdate_range("2021-01-04", periods=3)
    symbol = "600101.SS"
    _write_bars(test_db, symbol, days, [10.0, 10.0, 10.0])
    config = _config(registry, [symbol], gates=[_dated_gate(days[1])])
    version, user = _seed_live(test_db, config, "pending-executable")
    test_db.create_manual_trade(user["id"], symbol, days[0].date().isoformat(), 10.0, 100)

    first = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=_as_of(days[1]), initial_capital=10_000, registry=registry,
    )
    assert len(first["sells"]) == 1
    assert first["sells"][0]["executable"] is True
    assert first["pending_exits"] == [{
        "symbol": symbol, "decision_date": days[1].date().isoformat(),
        "source": "portfolio", "reason": "review_exit_all",
        "module_ref": "review_dated_liquidation@1",
    }]

    # No manual sell is recorded: the executable instruction was not executed.
    second = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=_as_of(days[2]), initial_capital=10_000, registry=registry,
    )
    assert second["pending_exits"] == first["pending_exits"]
    assert len(second["sells"]) == 1
    assert second["sells"][0]["symbol"] == symbol
    assert second["sells"][0]["executable"] is True
    assert second["sells"][0]["reason"] == "review_exit_all"


def test_metadata_content_update_autoversions_and_lifecycle_is_as_of(test_db):
    symbol = "600102.SS"
    old_known = "2020-01-01 00:00:00"
    test_db.save_instrument_metadata([{
        "symbol": symbol, "name": "old", "category_l2": "2020旧值",
        "asset_type": "stock", "start_date": "2020-01-01", "known_at": old_known,
    }])
    test_db.save_instrument_metadata([{
        "symbol": symbol, "category_l2": "新分类", "delist_date": "2020-12-31",
    }])

    current = test_db.get_instrument_metadata(symbol)
    assert current["known_at"] != old_known
    old = test_db.get_instrument_metadata_as_of([symbol], "2021-06-01 00:00:00")[symbol]
    assert old["category_l2"] == "2020旧值"
    assert old.get("delist_date") is None
    with test_db.connect() as conn:
        rows = conn.execute(
            "SELECT known_at,payload_json FROM instrument_metadata_history WHERE symbol=? ORDER BY known_at",
            (symbol,),
        ).fetchall()
    assert len(rows) == 2
    assert json.loads(rows[0]["payload_json"])["category_l2"] == "2020旧值"

    gateway = Gateway(test_db)
    trade_day = date(2021, 1, 4)
    assert gateway.get_lifecycle_status(symbol, trade_day, datetime(2021, 6, 1)) == "listed"
    assert gateway.get_lifecycle_status(
        symbol, trade_day, datetime(2027, 1, 1),
    ) == "delisted"


@pytest.mark.parametrize("policy", ["terminal_unresolved", "write_off"])
def test_live_delisting_requires_explicit_terminal_settlement(test_db, registry, policy):
    days = pd.DatetimeIndex(["2020-12-30", "2020-12-31", "2021-01-04"])
    symbol = "600103.SS"
    _write_bars(
        test_db, symbol, days, [10.0, 10.0, 10.0],
        delist_date="2020-12-31", list_status="D", enabled=0,
    )
    config = _config(registry, [symbol])
    version, user = _seed_live(test_db, config, f"live-delisting-{policy}")
    test_db.create_manual_trade(user["id"], symbol, "2020-12-30", 10.0, 100)
    kwargs = dict(
        db=test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=_as_of(days[2]), initial_capital=10_000, registry=registry,
        settlement_policy=policy,
    )
    if policy == "terminal_unresolved":
        with pytest.raises(BacktestError, match="terminal_unresolved"):
            generate_daily_list(**kwargs)
        return

    target = generate_daily_list(**kwargs)
    assert target["terminal_events"] == [{
        "status": "terminal_write_off", "date": "2021-01-04",
        "symbols": [symbol], "cash_proceeds": 0.0,
    }]
    assert target["sells"] == []
    assert target["target_holdings"] == []
    assert target["cash_est"] == 9_000.0


def test_category_filter_exclude_st_distinguishes_positive_negative_unknown(test_db):
    symbols = ["600104.SS", "600105.SS", "600106.SS"]
    day = date(2021, 1, 4)
    for symbol in symbols:
        test_db.save_instrument_metadata([{
            "symbol": symbol, "name": symbol, "asset_type": "stock", "enabled": 1,
            "start_date": "2020-01-01", "known_at": "2020-01-01 00:00:00",
        }])
    for symbol in symbols[:2]:
        test_db.save_stock_st_coverage({
            "symbol": symbol, "coverage_start": "2021-01-01", "coverage_end": "2021-12-31",
            "known_at": "2020-12-01 00:00:00", "source": "review", "data_version": 1,
        })
    test_db.save_stock_st_days([{
        "symbol": symbols[0], "trade_date": day.isoformat(),
        "known_at": "2020-12-01 00:00:00", "source": "review", "data_version": 1,
    }])
    bound = Gateway(test_db).bind(as_of=datetime(2021, 1, 4, 15), caller_layer="portfolio")
    ctx = SimpleNamespace(date=day, as_of=bound.as_of, gateway=bound)

    universe = CategoryFilterUniverse({"asset_type": "all", "exclude_st": True})
    assert [member.symbol for member in universe.members(ctx)] == [symbols[1]]
    assert {(row["symbol"], row["reason"]) for row in universe.coverage_report} == {
        (symbols[0], "ST"), (symbols[2], "ST_unknown"),
    }


def test_live_exit_all_covers_holding_that_left_universe(test_db, registry):
    days = pd.bdate_range("2020-11-02", periods=25)
    old, benchmark, new = "600107.SS", "510300.SS", "510500.SS"
    _write_bars(test_db, old, days, np.full(len(days), 10.0))
    _write_bars(test_db, benchmark, days, np.linspace(30.0, 10.0, len(days)), asset_type="etf")
    _write_bars(test_db, new, days, np.full(len(days), 10.0), asset_type="etf")
    config = _config(registry, [benchmark, new], gates=[{
        "module": "market_regime_exit@1",
        "params": {"benchmark": benchmark, "ma": 20, "halt_new": True},
    }])
    version, user = _seed_live(test_db, config, "exit-all-old-holding")
    test_db.create_manual_trade(user["id"], old, days[0].date().isoformat(), 10.0, 100)

    target = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=_as_of(days[-1]), initial_capital=100_000, registry=registry,
    )
    assert [item["symbol"] for item in target["sells"]] == [old]
    assert target["sells"][0]["reason"] == "market_regime_exit"
    assert target["sells"][0]["executable"] is True
    assert target["buys"] == []
    assert target["target_holdings"] == []


def test_live_blocked_sell_preserves_cash_holding_and_pending(test_db, registry):
    days = pd.bdate_range("2021-01-04", periods=3)
    symbol = "600108.SS"
    _write_bars(test_db, symbol, days, [10.0, 9.0, 9.0])
    config = _config(registry, [symbol], gates=[_dated_gate(days[1])])
    version, user = _seed_live(test_db, config, "blocked-sell-state")
    test_db.create_manual_trade(user["id"], symbol, days[0].date().isoformat(), 10.0, 100)

    target = generate_daily_list(
        test_db, strategy_version_id=version["id"], user_id=user["id"],
        as_of=_as_of(days[1]), initial_capital=10_000, registry=registry,
    )
    assert len(target["sells"]) == 1
    assert target["sells"][0]["executable"] is False
    assert target["sells"][0]["tradability"]["is_limit_down"] is True
    assert target["cash_est"] == 9_000.0
    assert target["target_holdings"] == [symbol]
    assert target["pending_exits"] == [{
        "symbol": symbol, "decision_date": days[1].date().isoformat(),
        "source": "portfolio", "reason": "review_exit_all",
        "module_ref": "review_dated_liquidation@1",
    }]


def _seed_review_parents(db):
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO research_sessions(session_id,kind,label) VALUES (?,?,?)",
            ("S-FIN", "ai", "review-finisher"),
        )
        conn.execute(
            "INSERT INTO research_topics(id,title,question,owner_session,created_by) VALUES (?,?,?,?,?)",
            ("T-FIN", "review", "review projection", "S-FIN", "ai"),
        )
        conn.execute(
            """INSERT INTO research_charters
               (id,topic_id,version,claim_scope,objective_json,axes_json,budget_json,stop_rules_json,created_by)
               VALUES (?,?,1,?,?,?,?,?,?)""",
            ("CH-FIN", "T-FIN", "bounded", "{}", "{}", "{}", "{}", "S-FIN"),
        )
        conn.execute(
            "INSERT INTO research_batch_protocols(id,charter_id,version,planned_trials,created_by) VALUES (?,?,1,1,?)",
            ("BP-FIN", "CH-FIN", "S-FIN"),
        )
        conn.execute(
            """INSERT INTO research_protocol_cells
               (id,protocol_id,family_key,role,evaluation_module,hypothesis,planned_spec_json,required,expected_information)
               VALUES (?,?,?,?,?,?,?,1,?)""",
            ("C-FIN", "BP-FIN", "review", "anchor", "portfolio_backtest@1",
             "projection", "{}", "complete evidence"),
        )


def _make_projection_db(path):
    db = Database(path, schema_profile="research")
    _seed_review_parents(db)
    spec = {"window": ["2020-01-01", "2020-12-31"], "marker": "current-spec"}
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_experiments
               (id,title,owner_session,created_by,topic_id,evaluation_module,subject_key,
                spec_json,hypothesis,status,attempt_index)
               VALUES (?,?,?,?,?,?,?,?,?,?,1)""",
            ("E-CURRENT", "current", "S-FIN", "ai", "T-FIN", "portfolio_backtest@1",
             "subject-current", json.dumps(spec), "current evidence", "verdicted"),
        )
        conn.execute(
            """INSERT INTO research_experiments
               (id,title,owner_session,created_by,topic_id,evaluation_module,subject_key,
                spec_json,hypothesis,parent_experiment_id,status,attempt_index,is_reproduction,error)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,1,1,?)""",
            ("E-HISTORY", "failed reproduction", "S-FIN", "ai", "T-FIN", "portfolio_backtest@1",
             "subject-current", "{}", "history summary", "E-CURRENT", "failed", "synthetic boom"),
        )
        conn.execute(
            "INSERT INTO research_experiment_protocol_links(experiment_id,protocol_cell_id,family_key,role) VALUES (?,?,?,?)",
            ("E-CURRENT", "C-FIN", "review", "anchor"),
        )
        conn.execute(
            "INSERT INTO engine_runs(run_id,kind,status,data_version) VALUES (?,?,?,?)",
            ("R-CURRENT", "backtest", "finished", 7),
        )
        conn.execute(
            """INSERT INTO research_runs
               (id,experiment_id,engine_run_id,window_start,window_end,window_kind,holdout_touched)
               VALUES (?,?,?,?,?,?,0)""",
            ("RR-CURRENT", "E-CURRENT", "R-CURRENT", "2020-01-01", "2020-12-31", "sample"),
        )
        conn.execute(
            """INSERT INTO research_verdicts
               (id,experiment_id,baseline_json,evidence_json,warnings_json,report_json,
                suggested_verdict,final_verdict,reasoning,confirmed_by)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            ("V-CURRENT", "E-CURRENT", "{}",
             json.dumps({"performance_grade": "potential", "experiment_summary": {"annual_return": 0.01}}),
             "[]", json.dumps({"resolved_config_yaml": "name: review"}),
             "inconclusive", "inconclusive", "synthetic", "S-FIN"),
        )
    return db


def test_review_input_current_is_complete_and_failed_reproduction_is_summary(tmp_path, registry):
    db = _make_projection_db(tmp_path / "review-input.db")
    service = ResearchService(db, registry=registry, topics_dir=tmp_path / "topics")

    payload = service.build_review_input(topic_id="T-FIN", protocol_id="BP-FIN")
    assert [row["id"] for row in payload["current_batch"]] == ["E-CURRENT"]
    current = payload["current_batch"][0]
    assert current["spec"]["marker"] == "current-spec"
    assert current["evidence"]["experiment_summary"]["annual_return"] == 0.01
    assert current["planned_actual"] == {"planned": 1, "actual": 1}
    assert [row["engine_run_id"] for row in current["run_rows"]] == ["R-CURRENT"]
    assert current["data_version"] == 7

    assert [row["id"] for row in payload["experiments"]] == ["E-HISTORY"]
    history = payload["experiments"][0]
    assert history["status"] == "failed"
    assert history["is_reproduction"] is True
    assert history["parent_experiment_id"] == "E-CURRENT"
    assert history["error"] == "synthetic boom"
    assert history["spec_hash"] and history["source_evidence_hash"]
    assert not {"spec", "evidence", "run_rows"}.intersection(history)


def _insert_live_revision(db, revision_id, kind, target):
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO portfolio_live_list_revisions
               (revision_id,list_date,strategy_version_id,user_id,revision_kind,as_of,target_json,created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (revision_id, "2021-01-04", "review@1", 1, kind,
             f"2021-01-04 {kind}", json.dumps(target, sort_keys=True),
             "2021-01-04 14:30:00" if kind == "intraday_1430" else "2021-01-04 15:30:00"),
        )


def test_compare_list_revisions_separates_exact_price_qty_and_signal_changes(test_db):
    def action(symbol, price, qty):
        return {"symbol": symbol, "ref_price": price, "qty": qty}

    intraday = [
        action("AAA.SS", 10, 100), action("BBB.SS", 20, 200),
        action("CCC.SS", 30, 300), action("DDD.SS", 40, 400),
        action("GONE.SS", 50, 500),
    ]
    eod = [
        action("AAA.SS", 11, 110), action("BBB.SS", 21, 200),
        action("CCC.SS", 30, 330), action("DDD.SS", 40, 400),
        action("NEW.SS", 60, 600),
    ]
    _insert_live_revision(test_db, "LR-I", "intraday_1430", {"revision_id": "LR-I", "buys": intraday})
    _insert_live_revision(test_db, "LR-E", "eod", {"revision_id": "LR-E", "buys": eod})

    result = compare_list_revisions(
        test_db, list_date="2021-01-04", strategy_version_id="review@1", user_id=1,
    )
    assert result["price_diffs"] == [
        {"side": "buy", "symbol": "AAA.SS", "intraday_ref_price": 10, "eod_ref_price": 11},
        {"side": "buy", "symbol": "BBB.SS", "intraday_ref_price": 20, "eod_ref_price": 21},
    ]
    assert result["qty_mismatches"] == [
        {"side": "buy", "symbol": "AAA.SS", "intraday_qty": 100, "eod_qty": 110},
        {"side": "buy", "symbol": "CCC.SS", "intraday_qty": 300, "eod_qty": 330},
    ]
    assert result["signal_flips"] == [
        {"side": "buy", "symbol": "GONE.SS", "intraday": "present", "eod": "absent"},
        {"side": "buy", "symbol": "NEW.SS", "intraday": "absent", "eod": "present"},
    ]
    assert result["revision_ids"] == {"intraday_1430": "LR-I", "eod": "LR-E"}


def _create_minimal_legacy(path, profile):
    raw = sqlite3.connect(path)
    if profile in ("core", "market_snapshot"):
        raw.executescript("""
        CREATE TABLE instrument_metadata(
            symbol TEXT PRIMARY KEY, name TEXT, category_l1 TEXT, category_l2 TEXT, category_l3 TEXT,
            factor_tags TEXT, region_tag TEXT, priority_l1 INTEGER, priority_l2 INTEGER,
            priority_l3 INTEGER, sort_order INTEGER, source TEXT
        );
        CREATE TABLE stock_st_daily(symbol TEXT NOT NULL, trade_date TEXT NOT NULL, PRIMARY KEY(symbol,trade_date));
        INSERT INTO instrument_metadata(symbol,name) VALUES ("600000.SS", "legacy");
        """)
    elif profile == "production":
        raw.executescript("""
        CREATE TABLE manual_trades(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, symbol TEXT NOT NULL,
            buy_date TEXT NOT NULL, buy_price REAL NOT NULL, shares REAL NOT NULL,
            status TEXT NOT NULL DEFAULT "open", sell_date TEXT, sell_price REAL,
            created_at TEXT, updated_at TEXT
        );
        INSERT INTO manual_trades(user_id,symbol,buy_date,buy_price,shares,created_at,updated_at)
        VALUES (1,"600000.SS","2020-01-02",10.0,100,"2020-01-02","2020-01-02");
        """)
    else:
        raw.executescript("""
        CREATE TABLE engine_orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, order_id TEXT NOT NULL,
            decision_date TEXT NOT NULL, target_fill_date TEXT NOT NULL, symbol TEXT NOT NULL,
            side TEXT NOT NULL, order_type TEXT NOT NULL DEFAULT "tail_market",
            intent_type TEXT NOT NULL, intent_value REAL NOT NULL,
            source TEXT NOT NULL DEFAULT "signal", status TEXT NOT NULL DEFAULT "pending",
            created_at TEXT, UNIQUE(run_id,order_id)
        );
        CREATE TABLE engine_fills(
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, order_id TEXT NOT NULL,
            symbol TEXT NOT NULL, fill_date TEXT NOT NULL, base_price REAL NOT NULL,
            slippage_base REAL NOT NULL DEFAULT 0, slippage_tail REAL NOT NULL DEFAULT 0,
            fill_price REAL NOT NULL, quantity INTEGER NOT NULL, commission REAL NOT NULL DEFAULT 0,
            stamp_tax REAL NOT NULL DEFAULT 0, fee_total REAL NOT NULL DEFAULT 0,
            cash_after REAL NOT NULL DEFAULT 0, created_at TEXT
        );
        INSERT INTO engine_orders(run_id,order_id,decision_date,target_fill_date,symbol,side,intent_type,intent_value,status)
        VALUES ("R-LEGACY","O-BUY","2020-01-02","2020-01-02","600000.SS","buy","quantity",100,"filled");
        INSERT INTO engine_orders(run_id,order_id,decision_date,target_fill_date,symbol,side,intent_type,intent_value,status)
        VALUES ("R-LEGACY","O-SELL","2020-01-03","2020-01-03","600000.SS","sell","quantity",100,"filled");
        INSERT INTO engine_fills(run_id,order_id,symbol,fill_date,base_price,fill_price,quantity)
        VALUES ("R-LEGACY","O-BUY","600000.SS","2020-01-02",10,10,100);
        INSERT INTO engine_fills(run_id,order_id,symbol,fill_date,base_price,fill_price,quantity)
        VALUES ("R-LEGACY","O-SELL","600000.SS","2020-01-03",11,11,100);
        """)
    raw.commit()
    raw.close()


def _assert_update_guard(db, table, row_id, column):
    id_column = "revision_id" if table == "portfolio_live_list_revisions" else "id"
    with db.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"UPDATE {table} SET {column}=? WHERE {id_column}=?", ("forbidden", row_id))


@pytest.mark.parametrize("profile", ["core", "market_snapshot", "research", "production"])
def test_minimal_legacy_profiles_migrate_with_reason_revision_review_guards(tmp_path, profile):
    path = tmp_path / f"legacy-{profile}.db"
    _create_minimal_legacy(path, profile)
    db = Database(path, schema_profile=profile)
    Database(path, schema_profile=profile)  # migration is idempotent

    if profile in ("core", "market_snapshot"):
        with db.connect() as conn:
            metadata_columns = {row["name"] for row in conn.execute("PRAGMA table_info(instrument_metadata)")}
            st_columns = {row["name"] for row in conn.execute("PRAGMA table_info(stock_st_daily)")}
            tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"asset_type", "start_date", "delist_date", "known_at"} <= metadata_columns
        assert {"known_at", "source", "data_version"} <= st_columns
        assert {"instrument_metadata_history", "stock_st_coverage"} <= tables
        assert db.get_instrument_metadata("600000.SS")["name"] == "legacy"
        return

    if profile == "production":
        with db.connect() as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(manual_trades)")}
            old = conn.execute("SELECT * FROM manual_trades").fetchone()
            triggers = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            conn.execute(
                """INSERT INTO portfolio_live_list_revisions
                   (revision_id,list_date,strategy_version_id,user_id,revision_kind,as_of,target_json)
                   VALUES ("LR-LEGACY","2021-01-04","review@1",1,"eod","2021-01-04 15:30:00","{}")""",
            )
        assert {"buy_revision_id", "sell_revision_id"} <= columns
        assert old["symbol"] == "600000.SS" and old["buy_revision_id"] is None
        assert {"trg_live_revisions_no_update", "trg_live_revisions_no_delete"} <= triggers
        _assert_update_guard(db, "portfolio_live_list_revisions", "LR-LEGACY", "target_json")
        return

    fills = EngineStore.load_fills(db, "R-LEGACY")
    assert len(fills) == 2
    assert all(row["reason"] == row["module_ref"] == "" for row in fills)
    rounds = pair_round_trips(fills)
    assert len(rounds) == 1
    assert rounds[0]["entry_reason"] == rounds[0]["exit_reason"] == "legacy_reason_unavailable"
    assert rounds[0]["entry_module_ref"] == rounds[0]["exit_module_ref"] == "legacy_reason_unavailable"

    _seed_review_parents(db)
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO research_reviews
               (id,topic_id,protocol_id,input_experiment_ids_json,reviewer_session,assessment_json,next_action_json)
               VALUES ("REV-LEGACY","T-FIN","BP-FIN","[]","S-FIN","{}","{}")""",
        )
        triggers = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert {
        "trg_research_reviews_no_update", "trg_research_reviews_no_delete",
        "trg_research_review_inputs_no_update", "trg_research_review_inputs_no_delete",
    } <= triggers
    _assert_update_guard(db, "research_reviews", "REV-LEGACY", "assessment_json")


@pytest.mark.parametrize(
    ("execution", "source", "upstream", "own"),
    [("tail_session@1", "upstream_rank", True, False),
     ("buffered_rotation@1", "own_momentum", False, True)],
)
def test_score_execution_preflight_declares_real_score_source(registry, execution, source, upstream, own):
    config = _config(registry, ["600109.SS"], execution=execution)
    result = score_execution_preflight(config)
    assert result["rank_module"] == "by_freshness@1"
    assert result["execution_module"] == execution
    assert result["score_source"] == source
    assert result["uses_upstream_rank"] is upstream
    assert result["uses_own_momentum"] is own
    assert result["score_consistent"] is True
    assert result["rank_result_supported"] is False
    assert validate_strategy_preflight(config)["rank_result_supported"] is False


def test_builtin_momentum_rank_populates_exact_rank_scores():
    class Panel:
        @staticmethod
        def series(symbol, field):
            assert field == "close"
            return {"AAA.SS": np.array([10.0, 11.0, 12.5]),
                    "BBB.SS": np.array([10.0, 10.0, 9.0])}[symbol]

    class NoSizing:
        @staticmethod
        def size(ctx, candidate, stop_est):
            return None

    events = [
        SignalEvent(symbol=symbol, kind="entry", date=date(2021, 1, 4), meta={})
        for symbol in ("BBB.SS", "AAA.SS")
    ]
    ctx = SimpleNamespace(
        date=date(2021, 1, 4), account=SimpleNamespace(positions={}),
        panel=Panel(), params={},
    )
    ranked, admitted = select_entries(
        ctx, events=events, exited_symbols=set(),
        modules={
            "rank": ByMomentumRank({"lookback": 2}), "sizing": NoSizing(),
            "position_risk": None, "execution": None, "portfolio_risk": [],
        },
    )
    assert admitted == []
    assert [event.symbol for event in ranked] == ["AAA.SS", "BBB.SS"]
    assert ctx.params["_rank_scores"] == {
        "AAA.SS": pytest.approx(0.25), "BBB.SS": pytest.approx(-0.10),
    }


def test_failed_backtest_run_persists_prior_gate_log(test_db, registry):
    days = pd.bdate_range("2020-12-30", periods=3)
    first, second = "600110.SS", "600111.SS"
    _write_bars(test_db, first, days, [10.0] * 3, delist_date=days[0].date().isoformat())
    _write_bars(test_db, second, days, [10.0] * 3)
    config = _config(registry, [first, second], gates=[{
        "module": "slot_limit@1", "params": {"max_positions": 1},
    }])

    with pytest.raises(BacktestError, match="terminal_unresolved"):
        run_backtest(
            test_db, config=config, registry=registry, start=days[0].date(), end=days[-1].date(),
            run_id="R-FAILED-GATE", store=True,
        )
    run = EngineStore.get_run(test_db, "R-FAILED-GATE")
    assert run["status"] == "failed"
    assert "terminal_unresolved" in run["error"]
    gate_rows = EngineStore.load_gate_log(test_db, "R-FAILED-GATE")
    assert len(gate_rows) == 1
    assert (gate_rows[0]["gate"], gate_rows[0]["symbol"]) == ("slot_limit", second)


def test_old_v1_evidence_receipt_is_explicitly_stale(tmp_path):
    db = _make_projection_db(tmp_path / "stale-receipt.db")
    service = EvidenceService(db)
    page = service.get_experiment_evidence("E-CURRENT", "spec")
    stale = dict(page["receipt"], projection_version="research_evidence.v1")
    with pytest.raises(ValueError, match="stale evidence receipt projection"):
        service.verify_receipt(stale)
