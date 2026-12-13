"""策略库（详设 §5.5）：入库版本化、不可变、完整血缘。

- 入库规则：config_hash 唯一、版本不可变（db 触发器强制）、可带产出实验 id
  或 benchmark 标记；删除只做软标记（retired_at），不影响已被引用的运行；
- "实验 = 基准 + diff" 在配置层成立：parent_version_id 指回基准版本，
  diff 可机器计算（strategy.apply_diff）。
"""

from __future__ import annotations

from portfolio.registry import ModuleRegistry


def row_to_dict(row) -> dict | None:
    """sqlite3.Row -> dict（本层自用；L3 不反向依赖 L4，评审 A-P1-2）。"""
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}  # noqa: SIM118 —— Row.keys() 是列名来源


def rows_to_dicts(rows) -> list[dict]:
    return [row_to_dict(r) for r in rows]

from portfolio.strategy import StrategyConfig, parse_strategy_yaml


class LibraryError(ValueError):
    pass


def ensure_strategy(
    db,
    strategy_id: str,
    *,
    name: str = "",
    description: str = "",
    is_benchmark: bool = False,
    is_blank_base: bool = False,
    created_by: str = "human",
) -> dict:
    """登记策略线（幂等）。strategy_id 形如 base-v1 / blank-base / bench-*。"""
    strategy_id = str(strategy_id or "").strip()
    if not strategy_id:
        raise LibraryError("strategy_id must be non-empty")
    with db.connect() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO portfolio_strategies
               (id, name, description, is_benchmark, is_blank_base, created_by)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                strategy_id,
                name or strategy_id,
                description,
                1 if is_benchmark else 0,
                1 if is_blank_base else 0,
                created_by,
            ),
        )
    return get_strategy(db, strategy_id)


def get_strategy(db, strategy_id: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM portfolio_strategies WHERE id = ?", (strategy_id,)
        ).fetchone()
    return row_to_dict(row)


def list_strategies(db, *, include_retired: bool = False) -> list[dict]:
    sql = "SELECT * FROM portfolio_strategies"
    if not include_retired:
        sql += " WHERE retired_at IS NULL"
    sql += " ORDER BY id"
    with db.connect() as conn:
        rows = conn.execute(sql).fetchall()
    return rows_to_dicts(rows)


def add_version(
    db,
    strategy_id: str,
    config: StrategyConfig,
    *,
    created_by: str = "human",
    experiment_id: str | None = None,
    parent_version_id: str | None = None,
) -> dict:
    """入库一个不可变版本（幂等：同 config_hash 复用已有版本行）。

    配置必须已通过 parse 校验（模块已注册、参数合法）。返回版本行
    （id = "<strategy_id>@<version>"）。
    """
    strategy = get_strategy(db, strategy_id)
    if strategy is None:
        raise LibraryError(f"strategy not registered: {strategy_id}")
    if strategy.get("retired_at"):
        # 退役策略线显式拒绝新写入（软删除语义=不再生长；
        # 已有版本不受影响，仍可被实验引用与回测）
        raise LibraryError(
            f"strategy line {strategy_id} is retired; new versions are rejected"
        )
    if parent_version_id is not None and get_version(db, parent_version_id) is None:
        raise LibraryError(f"parent version not found: {parent_version_id}")

    config_yaml = config.canonical_yaml()
    config_hash = config.config_hash()

    existing = _version_by_hash(db, config_hash)
    if existing is not None:
        if existing["strategy_id"] != strategy_id:
            raise LibraryError(
                f"config hash collides with another strategy line: "
                f"{existing['id']} vs new {strategy_id}"
            )
        # 同 config_hash 复用既有版本行时，若那份行
        # 已带有**另一个**实验的血缘，静默复用会丢掉本次实验的血缘（调用方仍
        # 收 ok:True）——"入库是唯一的门、必须完整实验血缘"（决策 8）被绕过。
        existing_exp = existing.get("experiment_id")
        if experiment_id and existing_exp != experiment_id:
            # 既有行**没有**血缘（如种子版本）时静默复用同样
            # 会让本次晋升的实验血缘消失——同样 fail-loud。
            origin = (
                f"experiment {existing_exp}" if existing_exp
                else "a version without experiment lineage（如种子/人工版本）"
            )
            raise LibraryError(
                f"config already exists as {existing['id']} from {origin}; "
                f"refusing silent reuse for experiment {experiment_id} "
                "—— 如需独立血缘请使用新的策略线"
            )
        return existing

    with db.connect() as conn:
        # R24B-F8：版本号分配（MAX+1）与 INSERT 必须同事务——此前是跨连接 TOCTOU，
        # 8 进程并发晋升同一条线实测 5/80 抛 `UNIQUE constraint failed:
        # portfolio_strategy_versions.strategy_id, version`，经 MCP 时被映射成
        # "internal error"（模型误判平台故障并盲目重试）。
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT MAX(version) AS v FROM portfolio_strategy_versions WHERE strategy_id = ?",
            (strategy_id,),
        ).fetchone()
        version = int(row["v"] or 0) + 1
        version_id = f"{strategy_id}@{version}"
        conn.execute(
            """INSERT INTO portfolio_strategy_versions
               (id, strategy_id, version, config_yaml, config_hash,
                parent_version_id, experiment_id, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                version_id,
                strategy_id,
                version,
                config_yaml,
                config_hash,
                parent_version_id,
                experiment_id,
                created_by,
            ),
        )
    return get_version(db, version_id)


def add_version_yaml(
    db,
    strategy_id: str,
    config_yaml: str,
    registry: ModuleRegistry,
    **kwargs,
) -> dict:
    """YAML 文本入库的便捷入口（解析 + 校验后走 add_version）。"""
    config = parse_strategy_yaml(config_yaml, registry)
    return add_version(db, strategy_id, config, **kwargs)


def get_version_by_hash(db, config_hash: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM portfolio_strategy_versions WHERE config_hash = ?",
            (config_hash,),
        ).fetchone()
    return row_to_dict(row)


def _version_by_hash(db, config_hash: str) -> dict | None:
    """兼容旧内部调用；公共查询入口为 get_version_by_hash。"""
    return get_version_by_hash(db, config_hash)


def get_version(db, version_id: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM portfolio_strategy_versions WHERE id = ?", (version_id,)
        ).fetchone()
    return row_to_dict(row)


def require_version(db, version_id: str) -> dict:
    row = get_version(db, version_id)
    if row is None:
        raise LibraryError(f"strategy version not found: {version_id}")
    return row


def list_versions(db, strategy_id: str) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT * FROM portfolio_strategy_versions
               WHERE strategy_id = ? ORDER BY version""",
            (strategy_id,),
        ).fetchall()
    return rows_to_dicts(rows)


def latest_version(db, strategy_id: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute(
            """SELECT * FROM portfolio_strategy_versions
               WHERE strategy_id = ? ORDER BY version DESC LIMIT 1""",
            (strategy_id,),
        ).fetchone()
    return row_to_dict(row)


def retire_strategy(db, strategy_id: str) -> dict:
    """软删除（软标记）：只禁止新引用处的展示，不影响已被引用的运行。"""
    strategy = get_strategy(db, strategy_id)
    if strategy is None:
        raise LibraryError(f"strategy not registered: {strategy_id}")
    with db.connect() as conn:
        conn.execute(
            """UPDATE portfolio_strategies
               SET retired_at = datetime('now','localtime') WHERE id = ?""",
            (strategy_id,),
        )
    return get_strategy(db, strategy_id)
