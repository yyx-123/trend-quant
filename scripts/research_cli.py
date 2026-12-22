"""研究 CLI 通道（薄通道厚服务；低频操作走脚本——不写页面入口）。

用法（在项目根目录）：
    .venv/Scripts/python.exe scripts/research_cli.py topics
    .venv/Scripts/python.exe scripts/research_cli.py propose-topic --title 止损 --question "硬止损还是吊灯？"
    .venv/Scripts/python.exe scripts/research_cli.py propose-experiment --topic T001 \
        --eval portfolio_backtest@1 --spec '{"base": "base-v1@1", "diff": [...]}' \
        --hypothesis "..." --run
    .venv/Scripts/python.exe scripts/research_cli.py ledger --subject base-v1
    .venv/Scripts/python.exe scripts/research_cli.py confirm E0001 --verdict confirmed --reasoning "..."
    .venv/Scripts/python.exe scripts/research_cli.py conclude T001 --conclusion "..."
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

READ_ONLY_COMMANDS = frozenset({
    "topics", "modules", "library", "ledger", "status", "get-experiment",
    "coverage", "review-input", "legacy-links",
})


def _service(db_path=None, market_db_path=None, topics_dir=None, *, readonly=False):
    from dotenv import load_dotenv

    from core import env
    from core.paths import (
        dotenv_path,
        research_db_path,
        research_market_db_path,
        research_topics_dir,
        resolve_project_path,
    )
    from data.storage.db import Database
    from research.api import ResearchService
    from research.bootstrap import (
        initialize_research_id_seq,
        seed_research_library,
        validate_research_db_path,
    )
    from research.modules import load_reviewed_modules
    from strategy_runtime import fresh_registry, register_builtin_modules

    load_dotenv(dotenv_path())
    if (
        sys.platform.startswith("linux")
        and db_path is None
        and not env.research_db_path_override()
    ):
        raise ValueError(
            "research CLI on Linux requires an explicit TREND_QUANT_RESEARCH_DB_PATH"
        )
    research_path = resolve_project_path(db_path or research_db_path())
    market_path = resolve_project_path(market_db_path or research_market_db_path())
    research_path = validate_research_db_path(research_path)
    if not market_path.exists():
        raise FileNotFoundError(f"research market database not found: {market_path}")

    db = Database(research_path, schema_profile="research", readonly=readonly)
    if not readonly:
        initialize_research_id_seq(db)
    market_db = Database(
        market_path,
        schema_profile="market_snapshot",
        readonly=True,
        immutable=env.research_market_immutable(),
    )
    registry = fresh_registry()
    register_builtin_modules(registry)
    load_reviewed_modules(db, registry)
    if not readonly:
        seed_research_library(db, registry)
    if topics_dir is not None:
        materialize_dir = resolve_project_path(topics_dir)
    elif env.research_topics_dir_override():
        materialize_dir = research_topics_dir()
    elif db_path is not None:
        materialize_dir = research_path.parent / "research_topics"
    else:
        materialize_dir = research_topics_dir()
    return ResearchService(
        db, market_db=market_db, registry=registry, topics_dir=materialize_dir
    )


def _json_arg(text: str, label: str, *, expected=dict):
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} 不是合法 JSON: {exc}") from exc
    if not isinstance(value, expected):
        raise TypeError(f"{label} 必须是 {expected.__name__}，收到 {type(value).__name__}")
    return value


def _emit_json(payload, out=None):
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    if not out:
        print(text)
        return
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".gz":
        import gzip

        path.write_bytes(gzip.compress(text.encode("utf-8")))
    else:
        path.write_text(text, encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(path)}, ensure_ascii=False))


def main() -> int:
    parser = argparse.ArgumentParser(prog="research-cli")
    # --db 仅用于独立 Research SQLite；Production 默认库在构造前拒绝。
    parser.add_argument("--db", default=None, help="Research SQLite（禁止 Production 默认库）")
    parser.add_argument("--market-db", default=None, help="只读行情库或不可变快照路径")
    parser.add_argument("--topics-dir", default=None, help="课题物化目录（缺省统一读环境/默认路径）")
    # T001/N2：会话归属参数——此前 CLI 通道固定 default human 会话，AI 会话
    # 只能绕道 Python 服务面注册（台账 created_by 清一色 human-default，
    # 与 MCP/Web 通道的 ai 会话归属不一致）。
    parser.add_argument("--session", default=None,
                        help="使用指定会话 id（缺省 = default human 会话）")
    parser.add_argument("--new-ai-session", default=None, metavar="LABEL",
                        help="注册新的 ai 会话（channel=cli）并使用")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("topics")
    p = sub.add_parser("modules", help="列出可用七槽模块与评估模块")
    p.add_argument("--slot", default="", help="可选：只列指定插槽")
    sub.add_parser("library", help="列出本地策略线与版本")
    p = sub.add_parser("get-experiment", help="读取实验详情、spec 与 verdict")
    p.add_argument("experiment_id")
    p.add_argument("--full", action="store_true")
    p.add_argument("--out", default=None)
    p = sub.add_parser("status", help="读取实验运行与判定状态")
    p.add_argument("experiment_id")
    p = sub.add_parser("propose-topic")
    p.add_argument("--title", required=True)
    p.add_argument("--question", required=True)

    p = sub.add_parser("link-legacy", help="登记新旧课题/实验/策略版本审计映射")
    p.add_argument("--topic", default=None)
    p.add_argument("--experiment", default=None)
    p.add_argument("--strategy-version", default=None)
    p.add_argument("--legacy-topic", default=None)
    p.add_argument("--legacy-experiment", default=None)
    p.add_argument("--archive", default="{}", help="来源库、报告和制品 JSON")
    p.add_argument("--replay-reason", default="")
    p = sub.add_parser("legacy-links", help="查询 legacy 映射")
    p.add_argument("--topic", default=None)

    p = sub.add_parser("create-charter")
    p.add_argument("--topic", required=True)
    p.add_argument("--claim-scope", required=True, choices=["local", "bounded", "general"])
    p.add_argument("--objective", required=True, help="JSON，至少含 primary")
    p.add_argument("--axes", required=True, help="JSON 对象")
    p.add_argument("--budget", required=True, help="JSON，至少含 max_experiments")
    p.add_argument("--stop-rules", required=True, help="JSON 对象")
    p.add_argument("--supersedes", default=None)
    p.add_argument("--approval", default=None, help="可选 JSON 审批记录")

    p = sub.add_parser("create-protocol")
    p.add_argument("--charter", required=True)
    p.add_argument("--cells", required=True, help="JSON 数组")
    p.add_argument("--supersedes", default=None)
    p.add_argument("--trigger-experiments", nargs="*", default=None)

    p = sub.add_parser("coverage")
    p.add_argument("--topic", required=True)
    p.add_argument("--full", action="store_true")
    p.add_argument("--out", default=None)

    p = sub.add_parser("review-input")
    p.add_argument("--topic", required=True)
    p.add_argument("--protocol", required=True)
    p.add_argument("--full", action="store_true")
    p.add_argument("--out", default=None)

    p = sub.add_parser("record-review")
    p.add_argument("--topic", required=True)
    p.add_argument("--protocol", required=True)
    p.add_argument("--experiments", nargs="+", required=True)
    p.add_argument("--assessment", required=True, help="ReviewAssessment JSON")
    p.add_argument("--reviewer-model", required=True)
    p.add_argument("--skill-git-hash", default="")
    p.add_argument("--input-hash", default=None)
    p.add_argument("--evidence-receipts", default="[]", help="真实服务回执 JSON 数组")

    p = sub.add_parser("propose-experiment")
    p.add_argument("--topic", required=True)
    p.add_argument("--eval", dest="evaluation_module", required=True)
    p.add_argument("--spec", required=True, help="JSON 字符串")
    p.add_argument("--hypothesis", required=True)
    p.add_argument("--protocol-cell", default=None, help="绑定冻结的 protocol cell id")
    p.add_argument("--title", default="")
    p.add_argument("--allow-duplicate", action="store_true")
    p.add_argument("--run", action="store_true")
    p.add_argument("--token", default=None, help="holdout 放行 token（触碰样本外时需要）")

    p = sub.add_parser("ledger")
    p.add_argument("--subject", default="")
    p.add_argument("--topic", default="")
    p.add_argument("--verdict", default="")

    p = sub.add_parser("confirm")
    p.add_argument("experiment_id")
    p.add_argument("--verdict", required=True, choices=["confirmed", "rejected", "inconclusive"])
    p.add_argument("--reasoning", required=True)

    p = sub.add_parser("rerun")
    p.add_argument("experiment_id")
    p.add_argument("--run", action="store_true",
                   help="复现实验入队后立即同步执行（R1-P3-10：纯 CLI 用法不再停在 queued）")
    p.add_argument("--token", default=None, help="holdout 放行 token（复现触碰样本外窗口时需要）")

    p = sub.add_parser("run")
    p.add_argument("experiment_id",
                   help="派发一个已登记未派发的实验（propose-experiment 未加 --run 时）")
    p.add_argument("--token", default=None, help="holdout 放行 token（触碰样本外窗口时需要）")

    p = sub.add_parser("recompute")
    p.add_argument("--old", dest="old_ref", required=True)
    p.add_argument("--new", dest="new_ref", required=True)
    p.add_argument("--limit", type=int, default=None)

    p = sub.add_parser("promote")
    p.add_argument("experiment_id")
    p.add_argument("--strategy-id", required=True)
    p.add_argument("--name", default="")

    p = sub.add_parser("propose-module", help="提交 DSL/Python 模块草稿并执行测试门")
    p.add_argument("--slot", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--version", required=True, type=int)
    p.add_argument("--kind", required=True, choices=["dsl", "python"])
    p.add_argument("--source", required=True)
    p.add_argument("--params-schema", default=None, help="可选 JSON 参数 schema")

    p = sub.add_parser("conclude")
    p.add_argument("topic_id")
    p.add_argument("--conclusion", required=True)
    p.add_argument("--grade", default="")
    p.add_argument("--claim-scope", default=None, choices=["local", "bounded"],
                   help="计划课题关题时必须显式给出结论边界")

    args = parser.parse_args()
    readonly = args.cmd in READ_ONLY_COMMANDS
    if readonly and getattr(args, "new_ai_session", None):
        print(json.dumps({"ok": False, "error": "--new-ai-session is forbidden for read-only commands"}))
        return 1
    try:
        service = _service(args.db, args.market_db, args.topics_dir, readonly=readonly)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    # 会话解析（T001/N2）：--new-ai-session 注册新 ai 会话 > --session 指定
    # 已有会话（不存在即拒）> 缺省 default human。
    if readonly:
        session = None
    elif getattr(args, "new_ai_session", None):
        session = service.register_session("ai", label=args.new_ai_session, channel="cli")
    elif getattr(args, "session", None):
        from research import sessions as research_sessions

        try:
            session = research_sessions.require_session(service.db, args.session)
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
    else:
        session = service.default_human_session()

    if args.cmd == "library":
        print(json.dumps({"ok": True, **service.list_library()}, ensure_ascii=False))
        return 0
    if args.cmd == "modules":
        print(json.dumps({
            "ok": True,
            "modules": service.list_modules(slot=args.slot or None),
            "evaluations": service.list_evaluations(),
        }, ensure_ascii=False))
        return 0
    if args.cmd == "get-experiment":
        if args.full:
            detail = service.get_experiment(args.experiment_id)
        else:
            from research.evidence_service import EvidenceService

            try:
                detail = EvidenceService(service.db).project_experiment(args.experiment_id)
            except ValueError:
                detail = None
        if detail is None:
            print(json.dumps({
                "ok": False, "error": f"experiment not found: {args.experiment_id}",
                "experiment": None,
            }, ensure_ascii=False))
            return 1
        _emit_json({"ok": True, "experiment": detail}, args.out)
        return 0
    if args.cmd == "status":
        try:
            status = service.run_status(args.experiment_id)
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "status": status}, ensure_ascii=False))
        return 0
    if args.cmd == "propose-module":
        try:
            draft = service.propose_module(
                session_id=session["session_id"], slot=args.slot, name=args.name,
                version=args.version, kind=args.kind, source=args.source,
                params_schema=(
                    _json_arg(args.params_schema, "--params-schema")
                    if args.params_schema else None
                ),
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        accepted = draft["status"] != "rejected"
        print(json.dumps({"ok": accepted, "draft": draft}, ensure_ascii=False))
        return 0 if accepted else 1

    if args.cmd == "link-legacy":
        try:
            link = service.link_legacy(
                topic_id=args.topic, experiment_id=args.experiment,
                strategy_version_id=args.strategy_version,
                legacy_topic_id=args.legacy_topic,
                legacy_experiment_id=args.legacy_experiment,
                archive=_json_arg(args.archive, "--archive"),
                replay_reason=args.replay_reason,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "link": link}, ensure_ascii=False))
        return 0
    if args.cmd == "legacy-links":
        print(json.dumps({
            "ok": True, "links": service.list_legacy_links(topic_id=args.topic),
        }, ensure_ascii=False))
        return 0

    if args.cmd == "create-charter":
        try:
            charter = service.create_charter(
                session_id=session["session_id"], topic_id=args.topic,
                claim_scope=args.claim_scope,
                objective=_json_arg(args.objective, "--objective"),
                axes=_json_arg(args.axes, "--axes"),
                budget=_json_arg(args.budget, "--budget"),
                stop_rules=_json_arg(args.stop_rules, "--stop-rules"),
                supersedes=args.supersedes,
                approval=_json_arg(args.approval, "--approval") if args.approval else None,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "charter": charter}, ensure_ascii=False))
        return 0
    if args.cmd == "create-protocol":
        try:
            protocol = service.create_protocol(
                session_id=session["session_id"], charter_id=args.charter,
                cells=_json_arg(args.cells, "--cells", expected=list),
                supersedes=args.supersedes,
                trigger_experiment_ids=args.trigger_experiments,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "protocol": protocol}, ensure_ascii=False))
        return 0
    if args.cmd == "coverage":
        _emit_json(service.coverage_topic(topic_id=args.topic, full=args.full), args.out)
        return 0
    if args.cmd == "review-input":
        try:
            payload = service.build_review_input(
                topic_id=args.topic, protocol_id=args.protocol, full=args.full,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        _emit_json(payload, args.out)
        return 0
    if args.cmd == "record-review":
        try:
            result = service.record_review(
                session_id=session["session_id"], topic_id=args.topic,
                protocol_id=args.protocol, input_experiment_ids=args.experiments,
                reviewer_model=args.reviewer_model, skill_git_hash=args.skill_git_hash,
                assessment=_json_arg(args.assessment, "--assessment"),
                input_hash=args.input_hash,
                evidence_receipts=_json_arg(
                    args.evidence_receipts, "--evidence-receipts", expected=list,
                ),
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "review": result}, ensure_ascii=False))
        return 0
    if args.cmd == "topics":
        for t in service.list_topics():
            print(f"{t['id']} [{t['status']}] {t['title']} — {t.get('conclusion') or ''}")
        return 0
    if args.cmd == "propose-topic":
        topic = service.propose_topic(
            session_id=session["session_id"], title=args.title, question=args.question
        )
        print(json.dumps(topic, ensure_ascii=False))
        return 0
    if args.cmd == "propose-experiment":
        # R22B-F8：CLI 侧此前直接把 json.loads 的结果透给服务层——spec 传成
        # `[1,2]`/`"abc"` 时抛 AttributeError，被下面的 `except Exception` 当成
        # 业务原因打印（`'list' object has no attribute 'get'`），而 MCP 侧同样
        # 输入由 schema 挡住并给明确文案。这里先做类型校验，两侧口径一致。
        try:
            spec_obj = json.loads(args.spec)
        except json.JSONDecodeError as exc:
            print(json.dumps({"ok": False, "error": f"--spec 不是合法 JSON: {exc}"},
                             ensure_ascii=False))
            return 1
        if not isinstance(spec_obj, dict):
            print(json.dumps({"ok": False,
                              "error": f"--spec 必须是 JSON 对象（收到 {type(spec_obj).__name__}）"},
                             ensure_ascii=False))
            return 1
        try:
            exp = service.propose_experiment(
                session_id=session["session_id"], title=args.title or args.evaluation_module,
                topic_id=args.topic, evaluation_module=args.evaluation_module,
                spec=spec_obj, hypothesis=args.hypothesis,
                protocol_cell_id=args.protocol_cell,
                allow_duplicate=args.allow_duplicate, auto_queue=False,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc),
                              "reasons": getattr(exc, "reasons", None)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "experiment_id": exp["id"], "status": exp["status"]},
                         ensure_ascii=False))
        if args.run:
            from core import run_freeze
            from research.pipeline import run_experiment, run_result_envelope

            # 冻结写包裹（GLM53F-P2-11）：同步通道与 worker 同口径——run 期间
            # 日更写任务冻结，防"一次 run 读到两版 qfq"（决策 A3）
            try:
                with run_freeze.research_run_frozen(service.market_db):
                    result = run_experiment(service.db, exp["id"], registry=service.registry, market_db=service.market_db,
                                            holdout_token=getattr(args, "token", None))
            except Exception as exc:      # 同 `run` 子命令（R23B-F6）
                print(json.dumps({"ok": False, "experiment_id": exp["id"],
                                  "run_status": "failed", "error": str(exc)},
                                 ensure_ascii=False))
                return 1
            run_env = run_result_envelope(result)   # R22B-F2：统一信封 + 失败退出码
            print(json.dumps(run_env, ensure_ascii=False))
            return 0 if run_env["run_status"] == "ran" else 1
        return 0
    if args.cmd == "run":
        # R22B-F5：派发一个"已登记未派发"的实验（run=False 攒批后的"再跑"入口）
        from core import run_freeze
        from research.pipeline import run_experiment, run_result_envelope

        exp = service.get_experiment(args.experiment_id)
        if exp is None:
            print(json.dumps({"ok": False, "error": f"experiment not found: {args.experiment_id}"},
                             ensure_ascii=False))
            return 1
        if exp.get("status") != "queued":
            print(json.dumps({"ok": False,
                              "error": f"experiment {args.experiment_id} not queued"
                                       f" (status={exp.get('status')})"}, ensure_ascii=False))
            return 1
        try:
            with run_freeze.research_run_frozen(service.market_db):
                result = run_experiment(service.db, args.experiment_id, registry=service.registry, market_db=service.market_db,
                                        holdout_token=getattr(args, "token", None))
        except Exception as exc:
            # R23B-F6：并发认领竞态时 `lifecycle.transition` 抛 LifecycleError——
            # 此前没有兜底 → stdout 全空、stderr 裸 traceback（MCP 同场景给
            # `{"ok": false, "error": ...}`）。三个 run 入口统一成结构化输出。
            print(json.dumps({"ok": False, "experiment_id": args.experiment_id,
                              "run_status": "failed", "error": str(exc)},
                             ensure_ascii=False))
            return 1
        run_env = run_result_envelope(result)
        print(json.dumps({"ok": True, "experiment_id": args.experiment_id, **run_env},
                         ensure_ascii=False))
        return 0 if run_env["run_status"] == "ran" else 1
    if args.cmd == "ledger":
        for row in service.search_ledger(
            subject_key=args.subject or None, topic_id=args.topic or None,
            final_verdict=args.verdict or None,
        ):
            print(f"{row['id']} [{row['status']}] {row['title']} → {row.get('final_verdict')}")
        return 0
    if args.cmd == "confirm":
        try:
            v = service.confirm_verdict(
                experiment_id=args.experiment_id, final_verdict=args.verdict,
                reasoning=args.reasoning, session_id=session["session_id"],
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "final": v["final_verdict"]}, ensure_ascii=False))
        return 0
    if args.cmd == "rerun":
        try:
            exp = service.rerun_experiment(
                experiment_id=args.experiment_id, session_id=session["session_id"],
                auto_queue=False,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        out = {"ok": True, "reproduction_of": args.experiment_id,
               "experiment_id": exp["id"],
               "attempt_index": exp["attempt_index"]}
        if getattr(args, "run", False):
            from core import run_freeze
            from research.pipeline import run_experiment, run_result_envelope

            try:
                # R3C-P3-1（Round 3 复核）：与 propose --run / MCP 同步路径 /
                # worker 同口径——研究 run 一律在冻结写任务的保护下执行
                with run_freeze.research_run_frozen(service.market_db):
                    v = run_experiment(
                        service.db, exp["id"], registry=service.registry, market_db=service.market_db,
                        holdout_token=getattr(args, "token", None),
                    )
            except Exception as exc:
                out["run_status"] = "failed"
                out["run_error"] = str(exc)
            else:
                # R22B-F2：成功/失败都用统一信封表达，"跑了但失败"不再伪装成成功
                env = run_result_envelope(v)
                out.update(env)
                if env["run_status"] == "failed" and not out.get("run_error"):
                    out["run_error"] = env.get("error")
        failed = out.get("run_status") == "failed"
        print(json.dumps(out, ensure_ascii=False))
        return 1 if failed else 0
    if args.cmd == "recompute":
        try:
            result = service.recompute_campaign(
                old_module_ref=args.old_ref, new_module_ref=args.new_ref,
                session_id=session["session_id"], limit=args.limit,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        # R3C-P3-3：skipped 必须可见（"哪些目标没复核"是 R1-P3-18 的修复面，
        # 此前只在返回值里、CLI 恰好是唯一能发起 campaign 的通道）
        print(json.dumps({"ok": True, "recomputed": len(result["recomputed"]),
                          "failed": len(result["failed"]),
                          "skipped": result.get("skipped", [])}, ensure_ascii=False))
        return 0
    if args.cmd == "promote":
        try:
            v = service.promote_to_library(
                experiment_id=args.experiment_id, strategy_id=args.strategy_id,
                session_id=session["session_id"], name=args.name,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "version_id": v["id"]}, ensure_ascii=False))
        return 0
    if args.cmd == "conclude":
        try:
            t = service.conclude_topic(
                topic_id=args.topic_id, conclusion=args.conclusion,
                session_id=session["session_id"], grade=args.grade or None,
                claim_scope=args.claim_scope,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "grade": t["conclusion_grade"]}, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
