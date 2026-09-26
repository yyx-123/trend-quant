"""holdout 工程化（详设 §6.6.4）。

- sample/holdout 窗口全局配置：sample=[2015-01-01, 2024-12-31]、
  holdout=[2025-01-01, now)（2026-09-23 用户决策：起点前移至 2015）；
- 任何评估模块取数窗口超 sample → 需 holdout_token（人审放行）+ 计数 +
  holdout_touched 记录；高原补跑、随机对照重算同样受限；
- 约束范围（决策 C3）：holdout 只约束**实验路径**；非实验路径不拦截，
  但触碰 holdout 窗口同样记录 holdout_touched——触碰必留痕；
- 生效时点：holdout 规则自阶段 5（L4 正式化）生效——**enforced 默认开**
  （建设期/测试显式 set_enforced(False) 关闭）；本模块从阶段 0 起提供
  窗口判定与留痕。
"""

from __future__ import annotations

import secrets

import pandas as pd

from research.errors import HoldoutError
from research.ledger import alloc_id, row_to_dict, rows_to_dicts
from research.sessions import require_human_session

DEFAULT_SAMPLE_START = "2015-01-01"
DEFAULT_SAMPLE_END = "2024-12-31"
DEFAULT_HOLDOUT_START = "2025-01-01"

_ENFORCE_KEY = "research.holdout_enforced"


def get_windows(db) -> dict:
    return {
        "sample_start": db.get_config("research.sample_start", DEFAULT_SAMPLE_START),
        "sample_end": db.get_config("research.sample_end", DEFAULT_SAMPLE_END),
        "holdout_start": db.get_config("research.holdout_start", DEFAULT_HOLDOUT_START),
    }


def is_enforced(db) -> bool:
    """holdout 卡控是否已生效（详设 §6.6.4：阶段 5 起生效——默认开，
    建设期/测试显式 set_enforced(False) 关闭）。"""
    return str(db.get_config(_ENFORCE_KEY, "1")).strip() in ("1", "true", "True")


def set_enforced(db, enabled: bool) -> None:
    db.set_config(_ENFORCE_KEY, "1" if enabled else "0")


def parse_window_bound(value, *, what: str = "window") -> str | None:
    """把窗口端点规范化为 ``YYYY-MM-DD`` 字符串（失败即 HoldoutError）。

    窗口判定此前按**原始字符串**比字典序，而取数侧
    用 ``pd.Timestamp`` 解析同一字符串——`"01/01/2026"`（`'0' < '2'`）、
    `" 2026-01-01"`（`' ' < '2'`）都会被判成"未触碰 holdout"，同时 panel 却
    真取到了 holdout 段的数据，留痕也一并说谎。必须解析后比较，且**解析失败
    即 fail-closed**（宁可拒，不可放行）。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        stamp = pd.Timestamp(text)
    except (ValueError, TypeError) as exc:
        raise HoldoutError(
            f"{what} bound {value!r} is not a valid date (YYYY-MM-DD required)"
        ) from exc
    if pd.isna(stamp):
        raise HoldoutError(f"{what} bound {value!r} is not a valid date")
    return stamp.date().isoformat()


def window_touches_holdout(db, start, end) -> bool:
    """窗口 [start, end] 是否与 holdout 段 [holdout_start, now) 相交。

    判定只依赖 ``end``（holdout 段是**未来**区间 ``[holdout_start, now)``，
    窗口是否与之相交由右端点决定；``start`` 的合法性由入口
    ``experiments.validate_window_spec`` 负责）。``end`` 经
    :func:`parse_window_bound` 解析后按**日期**比较，非日期输入抛
    HoldoutError（fail-closed）；``end`` 缺失/空白返回 False（未指定窗口，
    由调用方的 spec 校验与 runner 侧解析共同兜底）。
    """
    if start is None or end is None:
        return False
    if not str(start).strip() or not str(end).strip():
        return False
    holdout_start = parse_window_bound(
        get_windows(db)["holdout_start"], what="research.holdout_start"
    )
    end_day = parse_window_bound(end, what="window.end")
    return bool(end_day and holdout_start and end_day >= holdout_start)


def grant_token(
    db, *, session_id: str, purpose: str, experiment_id: str | None = None
) -> dict:
    """发放 holdout 放行 token（仅 human session；+ 计数留痕）。

    purpose 必须非空：发放是治理动作，purpose 是它唯一的
    留痕内容——校验下沉到源头，覆盖 Web 路由 / service 面 / 未来任何通道。
    """
    session = require_human_session(db, session_id)
    purpose = str(purpose or "").strip()
    if not purpose:
        raise HoldoutError("holdout token purpose must be non-empty")
    # 表单字段此前无长度上限、experiment_id 也不校验
    # 存在性——70k 字理由 / 200k 字 purpose / 指向不存在实验的 token 都能落库
    # （治理留痕指向空气 = 静默无效）。
    if len(purpose) > 200:
        raise HoldoutError("holdout token purpose too long (max 200 chars)")
    if experiment_id:
        from research.lifecycle import get_experiment

        if get_experiment(db, str(experiment_id)) is None:
            raise HoldoutError(f"experiment not found: {experiment_id}")
    with db.connect() as conn:
        # 凭证不可猜（R23-P1a 收口）：此前 id 是 4 位顺序号（H0001…），而
        # MCP 曾接受调用方直传 token、CLI 至今有 --token——顺序号 = 可猜的
        # **自授权凭证**（实测 AI 传全局 token 即越过样本外门并消费人发的凭证）。
        # R23 的修复只撤掉了 MCP 的裸 token 参数、未改 id 空间；这里保留
        # 顺序号作人类可读前缀（审计"第几号放行"），后缀加 12 位十六进制
        # 随机段（≈48 bit）——猜号路径关闭，消费仍按完整 id 精确匹配。
        tid = f"{alloc_id(conn, 'holdout_tokens', 'H', width=4)}-{secrets.token_hex(6)}"
        conn.execute(
            """INSERT INTO holdout_tokens (id, granted_by, purpose, experiment_id)
               VALUES (?, ?, ?, ?)""",
            (tid, session["session_id"], str(purpose or ""), experiment_id),
        )
    return get_token(db, tid)


def get_token(db, token_id: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM holdout_tokens WHERE id = ?", (token_id,)
        ).fetchone()
    return row_to_dict(row)


LINEAGE_MAX_DEPTH = 32


def experiment_lineage(db, experiment_id: str) -> list[str]:
    """本实验 + 沿 `parent_experiment_id` 回溯的**复现链**祖先 id（近→远）。

    R22B-F4 / R23B-F8：只沿 `parent_experiment_id` 走，且只从
    `is_reproduction=1` 的节点继续向上——放行范围严格限定"同一份 spec 的重跑链"。
    **单一真源**：自动带出 token（`pipeline._pick_unconsumed_token`）与绑定校验
    （本模块）必须用同一份链，否则出现"显式传能过、自动带出查不到"（实测二级复现）
    的错位。深度上限 `LINEAGE_MAX_DEPTH` 防御异常 lineage 环。
    """
    chain: list[str] = []
    current = str(experiment_id or "").strip()
    for _ in range(LINEAGE_MAX_DEPTH):
        if not current or current in chain:
            break
        chain.append(current)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT parent_experiment_id, is_reproduction FROM research_experiments WHERE id = ?",
                (current,),
            ).fetchone()
        if row is None or not row["is_reproduction"] or not row["parent_experiment_id"]:
            break
        current = str(row["parent_experiment_id"])
    return chain


def _token_covers_experiment(db, bound_experiment_id: str, experiment_id: str) -> bool:
    """token 绑定的实验是否覆盖本次实验（相等，或在本实验的复现链上）。"""
    bound = str(bound_experiment_id or "").strip()
    if not bound:
        return False
    return bound in experiment_lineage(db, experiment_id)


def list_tokens(db) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM holdout_tokens ORDER BY id").fetchall()
    return rows_to_dicts(rows)


def check_window(
    db,
    *,
    start: str | None,
    end: str | None,
    experiment_id: str | None = None,
    token_id: str | None = None,
) -> bool:
    """实验路径的窗口检查。返回 holdout_touched（是否触碰 holdout 段）。

    enforced 开启时：触碰 holdout 且无有效 token → HoldoutError；
    有 token 则消费之（一次性）。enforced 关闭时（建设期）只判定不拦截。
    """
    touched = window_touches_holdout(db, start, end)
    if not touched:
        return False
    if not is_enforced(db):
        return True
    if not token_id:
        raise HoldoutError(
            f"window [{start}, {end}] touches holdout; grant a holdout token first"
        )
    token = get_token(db, token_id)
    if token is None or token["consumed_at"] is not None:
        raise HoldoutError(f"invalid or consumed holdout token: {token_id}")
    # R22B-F4：复现实验（is_reproduction=1）重跑的是**同一份 spec**——token 发给的
    # 是"这件事"而不是某一个 id。严格按 id 绑定会让复现永远越不过样本外门
    # （实测 E0008 拿过 token，复现 E0009 仍失败且 token 未被消费，白烧一次试次）。
    # 沿 lineage 逐级回溯父实验即可（只放行复现链，不放行无关实验）。
    # R23B-F1（P1，安全）：**未绑定**（全局）token 只能在明确点名实验的调用里使用——
    # `experiment_id` 缺失时此前整段校验被跳过（返回 True，任何调用方都能消费它）。
    # R22 给 MCP 加了裸 token 参数后，4 位顺序号（H0001…）成了可猜的"自授权凭证"
    # （实测 AI 传全局 token 即越过样本外门并消费了人发的凭证），所以：
    # ① 全局 token 必须显式声明用途（`experiment_id` 非空即"这是一次具名实验运行"）；
    # ② MCP 通道不再接受裸 token（见 trend_mcp.research_tools，只放行绑定到本实验/
    #    本复现链的 token）。
    # R24B-F6：`"  "` 这类空白是真值、且此前从不校验实验是否存在 → 空白/不存在的
    # experiment_id 都能消费全局 token（fail-open 的边界）。统一 strip + 存在性校验。
    experiment_id = str(experiment_id or "").strip()
    if not experiment_id:
        raise HoldoutError(
            f"holdout token {token_id} requires an explicit experiment_id "
            "(unbound tokens cannot be consumed anonymously)"
        )
    if (
        token["experiment_id"]
        and token["experiment_id"] != experiment_id
        and not _token_covers_experiment(db, token["experiment_id"], experiment_id)
    ):
        raise HoldoutError(
            f"holdout token {token_id} is bound to experiment {token['experiment_id']}"
        )
    # R24B-F6：实验必须**真实存在**（放行绑定校验之后做，避免改掉"绑定到他人实验"
    # 的既有文案）——否则"编一个 id"就能消费全局（未绑定）token。
    with db.connect() as _conn:
        _exists = _conn.execute(
            "SELECT 1 FROM research_experiments WHERE id = ?", (experiment_id,)
        ).fetchone()
    if _exists is None:
        raise HoldoutError(
            f"holdout token {token_id} references unknown experiment {experiment_id}"
        )
    # 原子消费（TOCTOU：并发下检查+更新两步会让同一 token 被用两次）
    with db.connect() as conn:
        cur = conn.execute(
            """UPDATE holdout_tokens
               SET consumed_at = datetime('now','localtime')
               WHERE id = ? AND consumed_at IS NULL""",
            (token_id,),
        )
        if cur.rowcount == 0:
            raise HoldoutError(f"invalid or consumed holdout token: {token_id}")
    return True
