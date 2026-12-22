"""实验对象模型与创建校验（详设 §6.6.1 创建校验·入口卡控）。

骨架五条（对所有实验强制，平台 schema 只卡这些）：
1. hypothesis 非空且 ≥ 最小长度；
2. 对照可声明（评估模块注册表中存在且 spec 过该模块 schema）；
3. 单变量可判定（由模块 schema 机器检查）；
4. 引用合法（策略版本已冻结 / 模块已注册且为 reviewed 态 / 参数域内）；
5. attempt_index 平台赋值。

不合法实验**创建不了**——但尝试本身留痕（status=rejected_intake + 原因）。
"""

from __future__ import annotations

import re
from datetime import date

from research.errors import IntakeRejected, LifecycleError
from research.ledger import alloc_id, dumps, loads, row_to_dict
from research.lifecycle import get_experiment
from research.sessions import require_session
from research.topics import require_open_topic

MIN_HYPOTHESIS_LEN = 10


_ORDERED_SPEC_LISTS = frozenset({"diff", "gates", "members", "window", "children"})


def _normalize_spec_value(value, key: str | None = None):
    """仅无序集合排序；diff/gates/members/window 等顺序是策略语义。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 4)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return {str(k): _normalize_spec_value(v, str(k)) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        normalized = [_normalize_spec_value(v) for v in value]
        if key in _ORDERED_SPEC_LISTS:
            return normalized
        if key == "horizons":
            unique = {repr(item): item for item in normalized}
            normalized = list(unique.values())
        return sorted(normalized, key=lambda x: repr(x))
    return repr(value)


def _canonical_spec(spec: dict) -> tuple:
    """全 spec 的结构化签名（评审 DS-P1-5）——不只读 diff：

    event_study 的"同一事件换 context_filter/horizons/universe/window"与
    distribution 的"同指标换池/窗口"都是详设 §6.5.2 点名的另一个实验，
    签名必须区分它们；真重复（同 spec）才命中。
    """
    spec = spec or {}
    return tuple(sorted(
        (str(k), repr(_normalize_spec_value(v, str(k)))) for k, v in spec.items()
    ))


def _is_date_string(value) -> bool:
    import re

    return isinstance(value, str) and bool(re.match(r"^\d{4}-\d{2}-\d{2}$", value))


def _coerce_scalar(v):
    """标量归一化（GLM53F-P2-4 类型逃逸修复）：数值字符串 → int/float、
    "true"/"false" → bool——语义相同的值不得因 JSON 类型差异绕过两档检测。"""
    if isinstance(v, str):
        t = v.strip()
        if t.lower() in ("true", "false"):
            return t.lower() == "true"
        try:
            return int(t)
        except ValueError:
            pass
        try:
            return float(t)
        except ValueError:
            pass
    return v


# runner 侧以 `x or default` 取值的字段：falsy 值等价于省略（残留）
_FALSY_AS_DEFAULT = frozenset({"n_folds", "window_mode", "buckets"})


def _expand_platform_defaults(spec: dict, evaluation_module: str = "") -> dict:
    """把"省略 = 平台缺省值"的字段展开成显式值。

    重复检测的逃逸通道：跑过 `window=[2015-01-01, 2024-12-31]` 的实验，
    重提一个**不带 window 键**的同 diff 实验——键集不同被判"另一个实验"
    放行，实际取数窗口与原实验完全相同（runner 侧 `spec.get("window") or
    sample 默认`）。省略 ≠ 改问题。universe 同理（None/"liquidity_default"
    与缺省同为 enabled 全池）。展开后 exact/similar 判定才在同一语义层。

    模块感知：只展开该评估模块**声明**的字段——portfolio_backtest 的 spec
    没有 universe 键（不是它的声明字段），给它强加 universe 反而会被
    _spec_similar 判成"未知字段差异"误报相似。
    """
    from research.holdout import DEFAULT_SAMPLE_END, DEFAULT_SAMPLE_START

    expanded = dict(spec or {})
    known = _DECLARED_SPEC_FIELDS.get(str(evaluation_module or "").split("@")[0], set())
    if "window" in known and not expanded.get("window"):
        expanded["window"] = [DEFAULT_SAMPLE_START, DEFAULT_SAMPLE_END]
    if "universe" in known and expanded.get("universe") in (None, "liquidity_default"):
        expanded["universe"] = "liquidity_default"
    # 只展开 window/universe 不够——**显式写出**其余
    # 平台缺省值（`initial_capital: 1000000`、`window_mode: "static_holdout"`、
    # `n_folds: 4`、`expect: "positive"`…）解析出的 run 与省略它们**逐值相同**，
    # 却因键集不同被判"另一个实验"（exact 不命中、similar 直接 return False）
    # → 重复检测整体被绕过。缺省表是**单一真源**（下方 _MODULE_SPEC_DEFAULTS），
    # 与各 runner 的 `spec.get(k, default)` 对齐；新字段必须同时登记。
    module_key = str(evaluation_module or "").split("@")[0]
    for key, default in _MODULE_SPEC_DEFAULTS.get(module_key, {}).items():
        if key not in known:
            continue
        # **缺键或 None 都取平台缺省**——这正是"省略 ≡ 显式缺省"的归一。
        # 残留：runner 侧用 `spec.get(k, d) or d` 的字段（falsy 也落缺省）
        # ——`n_folds: 0` / `window_mode: ""` / `buckets: 0` 与省略等价，同样归一。
        current = expanded.get(key)
        if current is None or (key in _FALSY_AS_DEFAULT and not current):
            expanded[key] = default() if callable(default) else default
    # runner 侧 `primary_horizon` 的缺省不是常量而是 `horizons[0]`
    # 显式写出该值必须与省略等价）
    # 只对**声明并真正消费** primary_horizon 的模块现算（V8 反证：给
    # bucket_analysis 注入未声明字段会让其键集与省略形态不同 → 同 subject_key
    # 的第二个分桶实验被判 similar_to，整类实验被误杀；R4：backtest
    # 虽登记了该字段但 runner 不消费，同样不现算）。
    if module_key in ("event_study", "bucket_analysis") and expanded.get("primary_horizon") is None:
        horizons = expanded.get("horizons")
        if isinstance(horizons, (list, tuple)) and horizons:
            try:
                expanded["primary_horizon"] = int(horizons[0])
            except (TypeError, ValueError):
                pass
    return expanded


def _module_spec_defaults() -> dict[str, dict]:
    """各评估模块"省略即平台缺省"的字段表（重复检测归一的单一真源）。

    键必须与 `_DECLARED_SPEC_FIELDS` 一致；值用 callable 表达"每次现算"
    （如 window 依赖当前 holdout 配置的 sample 窗口）。
    """
    from research.holdout import DEFAULT_SAMPLE_END, DEFAULT_SAMPLE_START

    return {
        "portfolio_backtest": {
            "window": lambda: [DEFAULT_SAMPLE_START, DEFAULT_SAMPLE_END],
            "window_mode": "static_holdout",
            "n_folds": 4,
            "initial_capital": 1_000_000,
            # 以下均为**声明字段**，显式写出"不改变行为的
            # 值"此前会让键集不同而绕过重复检测（静默杠杆）
            "expect": "positive",
            "mc_bands": True,
            "is_compound": False,
            "compound_reason": "",
            # backtest 不使用 primary_horizon（由 event/bucket 消费）；
            # 声明即登记，取值 None 表示"不适用"
            "primary_horizon": None,
            "universe_provenance": None,
            "universe_reason": None,
        },
        "event_study": {
            "window": lambda: [DEFAULT_SAMPLE_START, DEFAULT_SAMPLE_END],
            "universe": "liquidity_default",
            "expect": "positive",
            "horizons": [5, 10, 20],
            "path_stats": False,
            # runner 侧缺省 = horizons[0]（下方 _expand_platform_defaults 现算）
            "primary_horizon": None,
            "context_filter": None,
        },
        "bucket_analysis": {
            "window": lambda: [DEFAULT_SAMPLE_START, DEFAULT_SAMPLE_END],
            "universe": "liquidity_default",
            "expect": "positive",
            "horizons": [10, 20],
            "buckets": 5,
            "primary_horizon": None,
        },
        "distribution": {
            "window": lambda: [DEFAULT_SAMPLE_START, DEFAULT_SAMPLE_END],
            "universe": "liquidity_default",
            "criterion": None,
        },
        "head_to_head": {
            "window": lambda: [DEFAULT_SAMPLE_START, DEFAULT_SAMPLE_END],
            "initial_capital": 1_000_000,
            "universe_provenance": None,
            "universe_reason": None,
        },
    }


_MODULE_SPEC_DEFAULTS = _module_spec_defaults()


def _values_similar(a, b) -> bool:
    """相似判定（DS-R2 P2 两档恢复）：结构相同，仅数值 ±10% / 日期 ±10 天。

    GLM53F-P2-4：先归一化标量（"2.0"≡2.0、"true"≡True、2≡2.0），再按结构
    递归——类型差异不再构成逃逸通道。
    """
    a, b = _coerce_scalar(a), _coerce_scalar(b)
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if isinstance(a, bool):  # 两者皆 bool（一真一假上方已排除）
            return a == b
        return abs(float(a) - float(b)) <= max(abs(float(a)), abs(float(b)), 1e-6) * 0.10
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if set(a) != set(b):
            return False
        return all(_values_similar(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)):
        if len(a) != len(b):
            return False
        return all(_values_similar(x, y) for x, y in zip(a, b))
    if _is_date_string(a) and _is_date_string(b):
        from datetime import date as _date

        try:
            da, db_ = _date.fromisoformat(a[:10]), _date.fromisoformat(b[:10])
        except ValueError:
            return False
        return abs((da - db_).days) <= 10
    return a == b


# 各评估模块的声明字段（DS-R2 P2：字段差异是"另一个实验"还是"加字段逃逸"
# 的分水岭——声明字段的差异按值判定；未知字段差异一律按可疑相似处理）
_DECLARED_SPEC_FIELDS = {
    "portfolio_backtest": {
        "base", "diff", "is_compound", "compound_reason", "window", "window_mode",
        "n_folds", "mc_bands", "initial_capital", "expect", "primary_horizon",
        "universe_provenance", "universe_reason",
    },
    "event_study": {
        "event", "context_filter", "universe", "horizons", "path_stats",
        "expect", "primary_horizon", "window",
    },
    "bucket_analysis": {
        "signal_module", "feature", "buckets", "horizons", "universe",
        "expect", "window", "primary_horizon",
    },
    "distribution": {"metric", "universe", "window", "criterion"},
    "head_to_head": {"base", "ref", "window", "initial_capital",
                     "universe_provenance", "universe_reason"},
}


def _spec_similar(a: dict, b: dict, *, evaluation_module: str) -> bool:
    """spec 级相似（两档第二档）：

    - 声明字段：每个差异都需通过 _values_similar（数值 ±10%/日期 ±10 天；
      字符串/布尔必须一致——换条件/换特征 = 另一个实验，放行）；
    - **未知字段差异：一律判相似**（DS-R2 P2："加一个平台不消费的字段就
      完全绕过"的逃逸必须被堵——未知字段一律要求显式确认）。
    """
    a, b = a or {}, b or {}
    known = _DECLARED_SPEC_FIELDS.get(str(evaluation_module or "").split("@")[0], set())
    extra = (set(a) | set(b)) - known
    if extra:
        return True  # 未知字段差异 → 可疑相似（要求确认）
    shared = set(a) & set(b)
    if set(a) != set(b):
        return False  # 声明字段增删 = 另一个实验（如 event 加 context_filter）
    return all(_values_similar(a[k], b[k]) for k in shared)


def find_duplicates(
    db, *, evaluation_module: str, subject_key: str, spec: dict, conn=None
) -> tuple[list[str], list[str]]:
    """两档重复检测（详设 §6.6.6 + DS-R2 P2）。返回 (exact_ids, similar_ids)。

    - exact：规范化 spec 完全一致 → 硬拒（allow_duplicate 不救——
      请改 spec 或走 rerun 复现）；
    - similar：同评估模块 + 同研究线 + 结构相同仅数值 ±10%/日期 ±10 天 →
      须显式确认（allow_duplicate=True 才放行），防"加字段/挪一天"逃逸。
    """
    from research.ledger import loads

    # 两侧先展开平台缺省（window/universe）——"省略键 = 用同一
    # 缺省"必须与显式写缺省判定一致，否则缺省即逃逸通道
    spec = _expand_platform_defaults(spec or {}, evaluation_module)
    target_sig = _canonical_spec(spec)
    target_norm = {k: _normalize_spec_value(v, str(k)) for k, v in spec.items()}
    # `conn` 传入时复用调用方的事务（R23B-F10：查重与 INSERT 必须看到同一快照，
    # 否则两个进程同时提同一 spec 会各自通过查重 → 双双落库，"完全重复硬拒"
    # 在并发下失效）
    if conn is not None:
        rows = conn.execute(
            """SELECT id, spec_json FROM research_experiments
               WHERE evaluation_module = ? AND subject_key = ?
                 AND status <> 'rejected_intake'
               ORDER BY id""",
            (evaluation_module, subject_key),
        ).fetchall()
    else:
        with db.connect() as _own:
            rows = _own.execute(
                """SELECT id, spec_json FROM research_experiments
                   WHERE evaluation_module = ? AND subject_key = ?
                     AND status <> 'rejected_intake'
                   ORDER BY id""",
                (evaluation_module, subject_key),
            ).fetchall()
    exact, similar = [], []
    for row in rows:
        existing = _expand_platform_defaults(
            loads(row["spec_json"], {}), evaluation_module
        )
        if _canonical_spec(existing) == target_sig:
            exact.append(row["id"])
        elif _spec_similar(
            target_norm, {k: _normalize_spec_value(v, str(k)) for k, v in existing.items()},
            evaluation_module=evaluation_module,
        ):
            similar.append(row["id"])
    return exact, similar


_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_window_spec(window) -> list[str]:
    """window 字段的入口校验。

    `window` 是**平台级**骨架字段（各评估模块共用），必须在入口统一卡形状，
    不能指望各模块的 `_spec_errors`——面板型三模块（event_study /
    bucket_analysis / distribution）此前都不看 window，而 holdout 判定按原始
    字符串比字典序、取数侧用 pandas 解析同一字符串，于是
    `["2024-01-01", "01/01/2026"]` / `" 2026-01-01"` 这类"格式不同、语义相同"
    的窗口既不触发 holdout 卡控、又照样取到 holdout 段数据（且留痕说谎）。

    这里收口为严格 ISO：两元素、`YYYY-MM-DD`、start < end。日期也可解析时
    才允许（`2024-02-31` 这类不存在的日期一并拒绝）。
    """
    if window is None:
        return []
    if not isinstance(window, (list, tuple)) or len(window) != 2:
        return ["spec.window must be a 2-element list [start, end] (YYYY-MM-DD)"]
    # 不做 strip：规范化的宽容度正是逃逸的温床（" 2026-01-01" 曾被判"未触碰"），
    # 入口要求**严格** ISO 字面量；holdout 侧另有解析后比较作为 fail-closed 兜底。
    start, end = str(window[0] if window[0] is not None else ""),         str(window[1] if window[1] is not None else "")
    errors: list[str] = []
    for label, value in (("start", start), ("end", end)):
        if not _ISO_DAY_RE.match(value):
            errors.append(f"spec.window.{label} must be YYYY-MM-DD, got {value!r}")
            continue
        try:
            date.fromisoformat(value)
        except ValueError:
            errors.append(f"spec.window.{label} is not a real date: {value!r}")
    if not errors and start >= end:
        errors.append(f"spec.window start must be < end ({start} >= {end})")
    return errors


def propose_experiment(
    db,
    *,
    session_id: str,
    title: str,
    topic_id: str,
    evaluation_module: str,
    spec: dict,
    hypothesis: str,
    parent_experiment_id: str | None = None,
    protocol_cell_id: str | None = None,
    registry=None,
    allow_duplicate: bool = False,
) -> dict:
    """创建实验（入口卡控）。返回实验行。

    骨架校验全部通过 → status=queued；任一不过 → status=rejected_intake
    并抛 IntakeRejected（实验行已落库留痕，id 在异常上可取）。
    """
    from research import evaluations

    session = require_session(db, session_id)
    topic = require_open_topic(db, topic_id)

    reasons: list[str] = []

    title = str(title or "").strip()
    if not title:
        reasons.append("title must be non-empty")

    # 骨架 1：假设先行
    hypothesis = str(hypothesis or "").strip()
    if len(hypothesis) < MIN_HYPOTHESIS_LEN:
        reasons.append(
            f"hypothesis must be non-empty and >= {MIN_HYPOTHESIS_LEN} chars"
        )

    # 骨架 2：对照可声明（评估模块已注册）
    module = evaluations.get_evaluation(evaluation_module)
    if module is None:
        reasons.append(f"evaluation module not registered: {evaluation_module}")

    if parent_experiment_id:
        parent = get_experiment(db, parent_experiment_id)
        if parent is None:
            reasons.append(f"parent experiment not found: {parent_experiment_id}")

    # 骨架 3/4：单变量可判定 + 引用合法（评估模块自己的 spec schema 机器检查）
    ctx = {"db": db, "registry": registry}
    if module is not None:
        try:
            reasons.extend(module.validate_spec(spec or {}, ctx))
        except Exception as exc:  # 模块 schema 自身的错误也视为不合法 spec
            reasons.append(f"spec validation failed: {exc}")

    resolved_configs = []
    if not reasons and registry is not None and module is not None:
        from research.preflight import validate_resolved_config

        try:
            if module.name == "portfolio_backtest":
                from portfolio import service as portfolio_service

                resolved, _ = portfolio_service.resolve_experiment_config(
                    db, base_version_id=str((spec or {}).get("base") or ""),
                    diff=(spec or {}).get("diff") or [], registry=registry,
                    new_name="preflight",
                )
                resolved_configs.append(resolved)
                validate_resolved_config(resolved, spec=spec, check_universe=False)
            elif module.name == "head_to_head":
                from portfolio.library import require_version
                from portfolio.strategy import parse_strategy_yaml

                for key in ("base", "ref"):
                    resolved = parse_strategy_yaml(
                        require_version(db, (spec or {})[key])["config_yaml"], registry
                    )
                    resolved_configs.append(resolved)
                    validate_resolved_config(resolved, spec=spec, check_universe=False)
        except Exception as exc:
            reasons.append(f"resolved config preflight failed: {exc}")

    # 骨架 3.5：window 形状与格式——平台级字段
    # 统一卡口，见 validate_window_spec 的说明。
    if isinstance(spec, dict) and "window" in spec:
        reasons.extend(validate_window_spec(spec.get("window")))

    # 骨架 5：attempt_index 平台赋值 = 同研究线（subject_key）已达入口的
    # 实验数 + 1（rejected_intake 未真正取证，不计入尝试次数）。
    # **分配与写入必须同事务**（R22B-F1）：此前 COUNT 与 INSERT 各用一个连接，
    # 并发下发（MCP 并行 tool call / 双击 / shell 并行）会读到同一份快照 →
    # 多个真实验拿到同一个 attempt_index，而 DSR/配对检验正是拿它当试验次数
    # （`stats/psr.py` 里 n_trials<=1 直接退化为 PSR(0)，多重检验校正失效），
    # 且 attempt_index 在 append-only 保护列内、**事后不可修**。
    # 这里先 `BEGIN IMMEDIATE` 拿写锁再 COUNT，INSERT 同事务提交（相等等待由
    # busy_timeout=30s 兜底）；另加唯一索引兜底（见 db.py 的
    # ux_research_experiments_line_attempt），撞号会当场报错而不是静默污染。
    protocol_cell = None
    subject_key = module.subject_key(spec or {}) if module is not None else ""

    status = "queued" if not reasons else "rejected_intake"
    reject_reason = "; ".join(reasons) if reasons else None

    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        planned = conn.execute(
            "SELECT 1 FROM research_charters WHERE topic_id = ? LIMIT 1", (topic_id,)
        ).fetchone()
        if planned is not None and not protocol_cell_id:
            reasons.append("planned topics require protocol_cell_id for every new experiment")
        if protocol_cell_id:
            from research import plans

            try:
                protocol_cell = plans._validate_cell_for_experiment(
                    conn,
                    protocol_cell_id=protocol_cell_id,
                    topic_id=topic_id,
                    evaluation_module=evaluation_module,
                    spec=spec or {},
                )
            except Exception as exc:
                reasons.append(f"protocol cell validation failed: {exc}")
        if not reasons:
            from research.preflight import validate_experiment_universe, validate_resolved_config

            try:
                for resolved in resolved_configs:
                    validate_resolved_config(
                        resolved, spec=spec, protocol_cell=protocol_cell,
                    )
                validate_experiment_universe(
                    spec or {}, protocol_cell=protocol_cell
                )
            except Exception as exc:
                reasons.append(f"universe authorization failed: {exc}")
        if reasons:
            status = "rejected_intake"
            reject_reason = "; ".join(reasons)
        # 查重**在同一事务内**（R23B-F10）：此前查重用独立连接、位于立即事务之前，
        # 两个进程只要都停在"查重通过、INSERT 之前"就会各自落一条真实验
        # （实测：同 spec/同研究线落库 2 条，拿到 attempt 1 与 2），"完全重复硬拒"
        # 的纪律在并发下失效。
        if not reasons:
            exact_dupes, similar_dupes = find_duplicates(
                db, evaluation_module=evaluation_module, subject_key=subject_key,
                spec=spec or {}, conn=conn,
            )
            if exact_dupes:
                reasons.append(
                    "duplicate_of: " + ",".join(exact_dupes)
                    + "（与历史实验完全重复，硬拒——请修改 spec 或用 rerun 复现；"
                    "注意：若原实验所在课题已关题，rerun 会被课题状态拒绝，"
                    "此时请新建课题并在 hypothesis 中显式声明为复现）"
                )
            elif similar_dupes and not allow_duplicate:
                reasons.append(
                    "similar_to: " + ",".join(similar_dupes)
                    + "（相似实验已存在，含失败记录；确认非重复发现后用 allow_duplicate=True 重提）"
                )
            if reasons:
                status = "rejected_intake"
                reject_reason = "; ".join(reasons)
        row = conn.execute(
            """SELECT COUNT(*) AS n FROM research_experiments
               WHERE subject_key = ? AND status <> 'rejected_intake'
                 AND is_reproduction = 0""",
            (subject_key,),
        ).fetchone()
        attempt_index = int(row["n"] or 0) + 1
        exp_id = alloc_id(conn, "research_experiments", "E", width=4)
        conn.execute(
            """INSERT INTO research_experiments
               (id, title, owner_session, created_by, topic_id, evaluation_module,
                subject_key, spec_json, hypothesis, parent_experiment_id,
                status, attempt_index, reject_reason)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                exp_id,
                title,
                session["session_id"],
                session["kind"],
                topic["id"],
                evaluation_module,
                subject_key,
                dumps(spec or {}),
                hypothesis,
                parent_experiment_id,
                status,
                attempt_index,
                reject_reason,
            ),
        )
        if protocol_cell is not None and not reasons:
            from research import plans

            try:
                plans.link_experiment_to_cell(
                    db,
                    experiment_id=exp_id,
                    protocol_cell_id=protocol_cell_id,
                    conn=conn,
                )
            except Exception as exc:
                reasons.append(f"protocol cell link failed: {exc}")
                status = "rejected_intake"
                reject_reason = "; ".join(reasons)
                conn.execute(
                    "UPDATE research_experiments SET status = 'rejected_intake', reject_reason = ? WHERE id = ?",
                    (reject_reason, exp_id),
                )

    exp = get_experiment(db, exp_id)
    if reasons:
        raise IntakeRejected(reasons, experiment_id=exp_id)
    return exp


def get_experiment_detail(db, experiment_id: str, registry=None) -> dict | None:
    """实验 + spec 解码 + verdicts（台账查询面）。"""
    from research.verdict import list_verdicts

    exp = get_experiment(db, experiment_id)
    if exp is None:
        return None
    exp["spec"] = loads(exp.get("spec_json"), {})
    exp["verdicts"] = list_verdicts(db, experiment_id)
    with db.connect() as conn:
        link = conn.execute(
            """SELECT l.*, c.protocol_id FROM research_experiment_protocol_links l
               JOIN research_protocol_cells c ON c.id = l.protocol_cell_id
               WHERE l.experiment_id = ?""",
            (experiment_id,),
        ).fetchone()
    exp["protocol_link"] = row_to_dict(link)
    return exp


def rerun_experiment(db, *, experiment_id: str, session_id: str) -> dict:
    """复现一个已到终态的实验（详设 §6.4.1："复现代码"= spec 本身）。

    语义（评审 DS-P1-2）：
    - 复制原实验的 topic/spec/hypothesis/evaluation_module，parent 指向原实验；
    - attempt_index 与原实验相同（复现不是新尝试，不收紧 DSR）；
    - is_reproduction=1 标记，后续尝试计数不计入；
    - 不走 propose 的骨架校验与重复检测（spec 当年已过校验；复现是显式平台动作）。

    已关闭课题可复现（2026-09-26 用户裁决，T001/N8）：原实现要求课题仍
    open（"关题不带在途实验"），叠加 exact 重复检测对 failed 实验同样硬拒
    ——被**工程事故**（非研究结论）污染的假设就此失去重验通道。放开后的
    安全论证：复现 is_reproduction=1 不计尝试计数（DSR 不动）、课题结论与
    量化摘要在 conclude 时已冻结（复现 verdict 不重算）、复现行只经
    materialize 追加进课题实验表（审计面更新，结论面不动）、attempt 唯一
    索引本身排除复现行（不撞号）。"关题不带在途实验"不变式仅在 conclude
    时点校验——复现让已关闭课题短暂携带在途实验，属该不变式的已裁决例外。
    """
    from research.sessions import require_session

    session = require_session(db, session_id)
    original = get_experiment(db, experiment_id)
    if original is None:
        raise LifecycleError(f"experiment not found: {experiment_id}")
    if original["status"] not in ("verdicted", "failed"):
        raise LifecycleError(
            f"only terminal experiments can be rerun (status={original['status']})"
        )
    # 课题必须存在且可追溯（append-only 下 topic_id 恒有效，此处仅取行——
    # concluded 不再阻断，见 docstring 的 N8 裁决）。
    from research import topics as topics_mod

    if topics_mod.get_topic(db, original["topic_id"]) is None:
        raise LifecycleError(
            f"original experiment topic not found: {original['topic_id']}"
        )

    from research.ledger import alloc_id

    with db.connect() as conn:
        new_id = alloc_id(conn, "research_experiments", "E", width=4)
        conn.execute(
            """INSERT INTO research_experiments
               (id, title, owner_session, created_by, topic_id, evaluation_module,
                subject_key, spec_json, hypothesis, parent_experiment_id,
                status, attempt_index, is_reproduction)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, 1)""",
            (
                new_id,
                f"复现 {experiment_id}",
                session["session_id"],
                session["kind"],
                original["topic_id"],
                original["evaluation_module"],
                original["subject_key"],
                original["spec_json"],
                original["hypothesis"],
                experiment_id,
                int(original["attempt_index"]),
            ),
        )
        original_link = conn.execute(
            "SELECT protocol_cell_id FROM research_experiment_protocol_links WHERE experiment_id = ?",
            (experiment_id,),
        ).fetchone()
        if original_link is not None:
            from research import plans

            plans.link_experiment_to_cell(
                db,
                experiment_id=new_id,
                protocol_cell_id=original_link["protocol_cell_id"],
                conn=conn,
            )
    return get_experiment(db, new_id)
