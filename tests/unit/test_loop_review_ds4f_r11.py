"""Round 11 修复钉子（round11-review.md 各项的回归锚）。

覆盖本轮 R11B 独立审计的三个材质性发现：
- ETF 最小变动单位是 0.001（不是 0.01）→ 按 0.01 舍入会产出假涨停/假跌停；
- 创业板系 ETF 的 ±20% 幅度判据漏掉"创业大盘"这类不含"创业板"的名称；
- 脏数据守卫：close<=0 不得产出 is_limit_down=True；极端因子（1e12）不得
  产出 limit_up=0.0 这类"像真值的坏数字"。
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pandas as pd
import pytest

from gateway.tradability import board_limit_pct, compute_tradability

ETF = "159865.SZ"          # 养殖ETF国泰（±10% 主板系 ETF）
ETF_NAME = "养殖ETF国泰"
CYB = "159814.SZ"          # 创业大盘ETF西部利得（±20% 创业板系）
CYB_NAME = "创业大盘ETF西部利得"
D1, D2 = date(2024, 9, 27), date(2024, 9, 30)


def _frame(symbol: str, name: str, close1: float, close2: float, **kw):
    return compute_tradability(
        None, symbols=[symbol], dates=[D1, D2],
        raw_closes={symbol: pd.Series({D1: close1, D2: close2})},
        ex_factors={symbol: kw.pop("ex_factors", [])},
        listing_dates={symbol: None},
        asset_info={symbol: {"asset_type": "etf", "name": name}},
        **kw,
    )


def _row(frame, day):
    return frame[frame["date"] == day].iloc[0]


def test_etf_tick_is_three_decimals_not_two():
    """ETF 限价按 0.001 舍入（实测数据：ETF 收盘第 3 位小数 0~9 均匀分布）。

    0.616 × 1.1 = 0.6776 → 0.001 口径 0.678；0.01 口径 0.68（高一档）。
    收盘 0.678 是**真涨停**：旧口径把它判成"没到涨停"（漏报），
    而 0.616 × 0.9 = 0.5544 → 0.001 口径 0.554（0.01 口径 0.55 更低）——
    收盘 0.554 是真跌停，旧口径同样漏报（卖不出/止损不阻塞的镜像错误）。
    """
    up = _row(_frame(ETF, ETF_NAME, 0.616, 0.678), D2)
    assert up["limit_up_price"] == 0.678, "ETF 涨停价必须按 0.001 舍入"
    assert bool(up["is_limit_up"]) is True, "收盘等于真涨停价 → 必须判涨停（旧口径漏报）"
    down = _row(_frame(ETF, ETF_NAME, 0.616, 0.554), D2)
    assert down["limit_down_price"] == 0.554, "ETF 跌停价必须按 0.001 舍入"
    assert bool(down["is_limit_down"]) is True, "收盘等于真跌停价 → 必须判跌停（旧口径漏报）"
    # 反向：低于真涨停价的价格不得判涨停（0.01 口径会把 0.677 误判为涨停）
    below = _row(_frame(ETF, ETF_NAME, 0.616, 0.677), D2)
    assert bool(below["is_limit_up"]) is False


def test_stock_tick_stays_two_decimals():
    """股票仍是 0.01 口径（主板规则不能被 ETF 修复带偏）。"""
    frame = compute_tradability(
        None, symbols=["600519.SS"], dates=[D1, D2],
        raw_closes={"600519.SS": pd.Series({D1: 10.005, D2: 11.01})},
        ex_factors={"600519.SS": []},
        listing_dates={"600519.SS": None},
        asset_info={"600519.SS": {"asset_type": "stock", "name": "贵州茅台"}},
    )
    row = _row(frame, D2)
    assert row["limit_up_price"] == 11.01  # 10.005×1.1=11.0055 → 分位 11.01
    assert row["limit_down_price"] == 9.0
    assert bool(row["is_limit_up"]) is True


def test_chinext_etf_by_name_keyword_chuangye():
    """名称含"创业"（不含"创业板"）的 ETF 也按 ±20%——159814 实测 0.2005。

    创业板 ETF 的幅度跟随标的指数板块：2024-09-30 前收 0.364 → 涨停 0.437
    （+20.05%）。按 ±10% 会产出假涨停（0.364×1.1=0.4004 → 0.400）与
    次日的假跌停（0.449 vs 0.419，实测 2024-10-09）。
    """
    assert board_limit_pct(CYB, asset_type="etf", name=CYB_NAME) == pytest.approx(0.20)
    row = _row(_frame(CYB, CYB_NAME, 0.364, 0.437), D2)
    assert row["limit_up_price"] == 0.437, "创业板系 ETF 涨停价按 +20% 计"
    assert bool(row["is_limit_up"]) is True
    # 10% 口径下 0.4 就会被判涨停——这个价格其实在带内
    inside = _row(_frame(CYB, CYB_NAME, 0.364, 0.400), D2)
    assert bool(inside["is_limit_up"]) is False


def test_zero_or_negative_close_never_claims_limit_down():
    """close<=0 是坏数据：不得据"0 <= 跌停价恒真"产出 is_limit_down=True。"""
    for bad in (0.0, -1.0):
        row = _row(_frame(ETF, ETF_NAME, 0.616, bad), D2)
        assert bool(row["is_limit_down"]) is False, f"close={bad} 不得判跌停"
        assert bool(row["is_limit_up"]) is False
        assert row["limit_down_price"] is not None, "限价本身仍应照常给出（仅不用于比较）"


def test_ex_factor_must_be_corroborated_by_observed_jump():
    """因子必须与观测跳变互证：极端/带内脏因子一律跳过，合法因子照常生效。

    曾经的纯幅值带（[1e-3, 1e3]）挡不住带内的脏因子——R12A-F2 实证 f=1e3 会产出
    `limit_up=0.001` 且 `is_limit_up=True`（与 1e12 同形）；f∈[0.78,1.28] 也会因
    基准价被压低而伪造涨停。现在改为：implied = raw(上一根) / raw(除权那根)，
    |log f − log implied| > max(25%, 3×tick/前收) 即跳过。
    """
    # ① 带外脏因子（1e12 / 1e-12 / 1e3 / 1e-3）与"带内但跳变严重不一致"的 f=2.0
    #    （夹具 implied=0.9085 → |log2 − log0.9085| = 0.789 > 0.6）都必须跳过
    for bad in (1e12, 1e-12, 1e3, 1e-3, 2.0):
        row = _row(_frame(ETF, ETF_NAME, 0.616, 0.678, ex_factors=[("2024-09-27", bad)]), D2)
        assert row["limit_up_price"] == 0.678, f"f={bad} 未被互证判据拦下"
    # ② 合法因子 + 匹配的 raw 跳变（0.616 → 0.410667 = /1.5）：照常生效
    #    0.616/1.5 = 0.41067 ×1.1 = 0.4517 → 0.452
    legit = compute_tradability(
        None, symbols=[ETF], dates=[D1, D2],
        raw_closes={ETF: pd.Series({D1: 0.616, D2: 0.410667})},
        ex_factors={ETF: [("2024-09-27", 1.5)]},
        listing_dates={ETF: None},
        asset_info={ETF: {"asset_type": "etf", "name": ETF_NAME}},
    )
    row = _row(legit, D2)
    assert abs(row["limit_up_price"] - 0.452) < 1e-9, "跳变互证的合法因子必须生效"
    # ③ 大额份额折算（f=0.2，跳变互证）：生效而非被幅值带误杀
    consol = compute_tradability(
        None, symbols=[ETF], dates=[D1, D2],
        raw_closes={ETF: pd.Series({D1: 0.616, D2: 3.08})},   # 0.616/0.2 = 3.08
        ex_factors={ETF: [("2024-09-27", 0.2)]},
        listing_dates={ETF: None},
        asset_info={ETF: {"asset_type": "etf", "name": ETF_NAME}},
    )
    assert abs(_row(consol, D2)["limit_up_price"] - 3.388) < 1e-9


def test_tail_slippage_whitelist_is_direction_sensitive():
    """尾滑点白名单必须对方向敏感（只有"更差"才可归因）。

    合法尾滑点只能让成交更差（买价抬升、卖价压低）——"更有利"的系统性价差
    不可能来自任何合法参数（滑点符号写反/取错参考价的典型形态），此前用
    `abs(价差)` 判带对方向盲，这类真实错误会在 ≤1.1% 带内被静默归入白名单。
    真实 run（510300.SS 2015-2024、191 笔）实测：不利 191 / 有利 0。
    """
    from engine.parity import attribute_diffs

    nav = [{"date": "2024-01-02", "equity": 100_000.0, "cash": 100_000.0,
            "positions_value": 0.0},
           {"date": "2024-01-03", "equity": 100_000.0, "cash": 100_000.0,
            "positions_value": 0.0}]

    def res_old(price, side):
        # 旧引擎成交行的键是 exec_price（新引擎是 price）——parity 归一化层
        # 按 exec_price 取值，用错键会被判 trade_shape_invalid
        return {"daily_nav": nav, "trades": [
            {"date": D1, "side": side, "qty": 100, "exec_price": price}]}

    def res_new(price, side):
        return {"daily_nav": nav, "trades": [
            {"date": D1, "side": side, "qty": 100, "price": price}]}

    for side, worse_price, better_price in (("BUY", 10.06, 9.94),
                                            ("SELL", 9.94, 10.06)):
        base = res_old(10.0, side)
        worse = attribute_diffs(res_new(worse_price, side), base)
        assert worse["classified"]["tail_slippage"] == 1, f"{side}: 更差的价差应可归因"
        assert worse["unexplained"] == [], f"{side}: 合法差异不得判超纲（防假阳性）"
        better = attribute_diffs(res_new(better_price, side), base)
        assert better["classified"]["tail_slippage"] == 0, \
            f"{side}: 系统性更有利的价差不得被白名单吸收"
        assert any(u.get("kind") == "trade_mismatch" for u in better["unexplained"]), \
            f"{side}: 更有利的价差必须判超纲"


def test_engine_runs_header_cannot_be_deleted(test_db):
    """run 头的可复现性锚点不得被 DELETE 抹掉。

    R11B 独立审计实测：`DELETE FROM engine_runs` 此前**成功**，而 13 张兄弟表
    （engine 子表 / 研究台账 / 组合版本）全部 ABORT——run 头的 config_hash /
    data_version / git_hash / resolved_config_yaml 是 §5.6 锚点，一条 DELETE
    即可抹掉口径来源而子证据行仍在。允许的生命周期更新（status/finished_at）
    必须仍然可用。
    """
    with test_db.connect() as conn:
        conn.execute(
            "INSERT INTO engine_runs (run_id, kind, strategy_ref, config_hash, "
            "resolved_config_yaml, run_params_json, data_version, engine_version, git_hash) "
            "VALUES ('R-del','backtest','x','h','y','{}',1,'v','g')"
        )
        conn.execute(
            "UPDATE engine_runs SET status='failed', finished_at='2024-01-02 00:00:00' "
            "WHERE run_id='R-del'"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM engine_runs WHERE run_id='R-del'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE engine_runs SET git_hash='tampered' WHERE run_id='R-del'")
