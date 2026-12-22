"""通道无关的服务面（详设 §6.7）：CLI/Web 皆为薄通道，服务层唯一。

AI 沙箱边界 = 这张清单：组合已审核模块提实验 + 读台账 + 保存模块草稿；
不能让未过测试门的代码进运行路径、不能改判定规则、不能碰 holdout
（grant_holdout 仅 human session）、不能删改记录。
"""

from __future__ import annotations

from pathlib import Path

from core.paths import research_topics_dir
from research import (
    experiments,
    holdout,
    lifecycle,
    modules,
    sessions,
    topics,
    verdict,
)
from research.errors import ResearchError
from research.ledger import loads

# 兼容 recompute 的旧导入；服务实例在构造时动态读取，避免导入期固化环境。
DEFAULT_TOPICS_DIR = research_topics_dir()


class ResearchService:
    def __init__(
        self, db, *, market_db=None, registry, worker=None,
        topics_dir: str | Path | None = None,
    ) -> None:
        self.db = db
        self.market_db = db if market_db is None else market_db
        self.registry = registry
        self.worker = worker  # ResearchWorker 或 None（同步模式）
        self.topics_dir = Path(topics_dir) if topics_dir is not None else research_topics_dir()
        if not getattr(db, "readonly", False):
            from research.evidence_service import ensure_evidence_signing_key

            ensure_evidence_signing_key(db)

    # ------------------------------------------------------------------
    # 会话
    # ------------------------------------------------------------------
    def register_session(self, kind: str, label: str = "", channel: str = "api") -> dict:
        return sessions.register_session(self.db, kind, label, channel)

    def default_human_session(self) -> dict:
        return sessions.get_or_create_default_human_session(self.db)

    # ------------------------------------------------------------------
    # 课题
    # ------------------------------------------------------------------
    def propose_topic(self, *, session_id: str, title: str, question: str) -> dict:
        return topics.create_topic(self.db, session_id=session_id, title=title, question=question)

    def link_legacy(self, **kwargs) -> dict:
        from research import legacy

        return legacy.create_legacy_link(self.db, **kwargs)

    def list_legacy_links(self, *, topic_id: str | None = None) -> list[dict]:
        from research import legacy

        return legacy.list_legacy_links(self.db, topic_id=topic_id)

    def create_charter(self, *, session_id: str, topic_id: str, claim_scope: str,
                       objective: dict, axes: dict, budget: dict, stop_rules: dict,
                       supersedes: str | None = None, approval: dict | None = None) -> dict:
        from research import plans

        if supersedes is not None:
            previous = plans.get_charter(self.db, supersedes)
            if previous is not None and budget != previous["budget"]:
                raise ResearchError(
                    "charter budget changes are not supported through the AI-facing service"
                )
        return plans.create_charter(
            self.db, session_id=session_id, topic_id=topic_id,
            claim_scope=claim_scope, objective=objective, axes=axes,
            budget=budget, stop_rules=stop_rules,
            supersedes=supersedes, approval=approval,
        )

    def create_protocol(self, *, session_id: str, charter_id: str, cells: list[dict],
                        supersedes: str | None = None,
                        trigger_experiment_ids: list[str] | None = None) -> dict:
        from research import plans

        return plans.create_protocol(
            self.db, session_id=session_id, charter_id=charter_id, cells=cells,
            supersedes=supersedes, trigger_experiment_ids=trigger_experiment_ids,
        )

    def list_charters(self, *, topic_id: str) -> list[dict]:
        from research import plans

        return plans.list_charters(self.db, topic_id=topic_id)

    def list_protocols(self, *, topic_id: str) -> list[dict]:
        from research import plans

        return plans.list_protocols(self.db, topic_id=topic_id)

    def get_protocol_cell(self, protocol_cell_id: str) -> dict | None:
        from research import plans

        return plans.get_protocol_cell(self.db, protocol_cell_id)

    def coverage_topic(self, *, topic_id: str, full: bool = False) -> dict:
        from research import coverage

        return coverage.build_topic_coverage(
            self.db, topic_id, projection="full" if full else "summary"
        )

    def build_review_input(self, *, topic_id: str, protocol_id: str, full: bool = False) -> dict:
        from research import coverage, plans, topics
        from research.evidence_service import EvidenceService, PROJECTION_VERSION, content_hash

        protocol = plans.get_protocol(self.db, protocol_id)
        if protocol is None:
            raise ValueError(f"protocol not found: {protocol_id}")
        charter = plans.get_charter(self.db, protocol["charter_id"])
        if charter is None or charter["topic_id"] != topic_id:
            raise ValueError(f"protocol {protocol_id} does not belong to topic {topic_id}")
        if full:
            return {
                "topic": topics.get_topic(self.db, topic_id),
                "charter": charter,
                "protocol": protocol,
                "coverage": coverage.build_topic_coverage(self.db, topic_id),
                "experiments": self.search_ledger(topic_id=topic_id, include_archived=True),
            }
        evidence_service = EvidenceService(self.db)
        current_cell_ids = {cell["id"] for cell in protocol["cells"]}
        with self.db.connect() as conn:
            links = conn.execute(
                "SELECT experiment_id, protocol_cell_id FROM research_experiment_protocol_links"
            ).fetchall()
            experiment_rows = conn.execute(
                "SELECT id FROM research_experiments WHERE topic_id=? ORDER BY id", (topic_id,)
            ).fetchall()
        current_ids = {
            row["experiment_id"] for row in links
            if row["protocol_cell_id"] in current_cell_ids
        }
        current_batch, history = [], []
        for row in experiment_rows:
            current = row["id"] in current_ids
            projected = evidence_service.project_experiment(row["id"], current=current)
            (current_batch if current else history).append(projected)
        topic = topics.get_topic(self.db, topic_id) or {}
        topic.pop("conclusion_summary_json", None)
        superseded_charters = [
            {"id": row["id"], "version": row["version"], "supersedes": row.get("supersedes"),
             "source_hash": content_hash(row)}
            for row in plans.list_charters(self.db, topic_id=topic_id)
            if row["id"] != charter["id"]
        ]
        superseded_protocols = [
            {"id": row["id"], "version": row["version"], "supersedes": row.get("supersedes"),
             "source_hash": content_hash(row)}
            for row in plans.list_protocols(self.db, topic_id=topic_id)
            if row["id"] != protocol_id
        ]
        payload = {
            "projection_version": PROJECTION_VERSION,
            "topic": topic, "charter": charter, "protocol": protocol,
            "superseded_charters": superseded_charters,
            "superseded_protocols": superseded_protocols,
            "coverage": coverage.build_topic_coverage(self.db, topic_id, projection="summary"),
            "current_batch": current_batch, "experiments": history,
            "data_version": next(
                (row["data_version"] for row in [*current_batch, *history] if row.get("data_version")),
                None,
            ),
        }
        payload["input_hash"] = content_hash(payload)
        return payload

    def record_review(self, *, session_id: str, topic_id: str, protocol_id: str,
                      input_experiment_ids: list[str], reviewer_model: str,
                      skill_git_hash: str, assessment: dict, input_hash: str | None = None,
                      evidence_receipts: list[dict] | None = None) -> dict:
        from research import review

        if input_hash is None:
            raise ValueError("record_review requires an explicit input_hash")
        expected_hash = self.build_review_input(
            topic_id=topic_id, protocol_id=protocol_id
        )["input_hash"]
        if input_hash is not None and input_hash != expected_hash:
            raise ValueError("review input_hash does not match current canonical projection")
        input_hash = input_hash or expected_hash

        return review.record_review(
            self.db, session_id=session_id, topic_id=topic_id, protocol_id=protocol_id,
            input_experiment_ids=input_experiment_ids, reviewer_model=reviewer_model,
            skill_git_hash=skill_git_hash, assessment=assessment,
            input_hash=input_hash, evidence_receipts=evidence_receipts or [],
        )

    def list_reviews(self, *, topic_id: str) -> list[dict]:
        from research import review

        return review.list_reviews(self.db, topic_id)

    def evidence_service(self):
        from research.evidence_service import EvidenceService

        return EvidenceService(self.db)

    def get_topic(self, topic_id: str) -> dict | None:
        topic = topics.get_topic(self.db, topic_id)
        if topic is not None:
            topic["experiment_ids"] = topics._topic_experiment_ids(self.db, topic_id)
        return topic

    def list_topics(self, status: str | None = None) -> list[dict]:
        return topics.list_topics(self.db, status=status)

    def conclude_topic(
        self, *, topic_id: str, conclusion: str, session_id: str,
        experiment_ids: list[str] | None = None, grade: str | None = None,
        claim_scope: str | None = None,
    ) -> dict:
        result = topics.conclude_topic(
            self.db, topic_id=topic_id, conclusion=conclusion,
            experiment_ids=experiment_ids, grade=grade, claim_scope=claim_scope,
        )
        self._materialize(topic_id)
        return result

    # ------------------------------------------------------------------
    # 实验
    # ------------------------------------------------------------------
    def propose_experiment(
        self, *, session_id: str, title: str, topic_id: str, evaluation_module: str,
        spec: dict, hypothesis: str, parent_experiment_id: str | None = None,
        protocol_cell_id: str | None = None,
        allow_duplicate: bool = False, auto_queue: bool = True,
    ) -> dict:
        exp = experiments.propose_experiment(
            self.db, session_id=session_id, title=title, topic_id=topic_id,
            evaluation_module=evaluation_module, spec=spec, hypothesis=hypothesis,
            parent_experiment_id=parent_experiment_id, protocol_cell_id=protocol_cell_id,
            registry=self.registry, allow_duplicate=allow_duplicate,
        )
        if auto_queue and self.worker is not None:
            self.worker.submit(exp["id"])
        return exp

    def get_experiment(self, experiment_id: str) -> dict | None:
        return experiments.get_experiment_detail(self.db, experiment_id)

    def list_experiments(self, **filters) -> list[dict]:
        return lifecycle.list_experiments(self.db, **filters)

    def run_status(self, experiment_id: str) -> dict:
        exp = lifecycle.require_experiment(self.db, experiment_id)
        latest = verdict.latest_verdict(self.db, experiment_id)
        return {
            "id": exp["id"], "status": exp["status"],
            "started_at": exp.get("started_at"), "finished_at": exp.get("finished_at"),
            "verdict": None if latest is None else {
                "suggested": latest["suggested_verdict"], "final": latest["final_verdict"],
            },
        }

    def get_run_status(self, experiment_id: str) -> dict:
        """运行状态（§6.7 服务面条目；run_status 的别名）。"""
        return self.run_status(experiment_id)

    def get_run_report(self, experiment_id: str) -> dict | None:
        """实验报告（verdict.report 完整明细 + 引擎 run 血缘；§6.5.0 完整报告）。"""
        detail = self.get_experiment(experiment_id)
        if detail is None:
            return None
        verdicts = detail.get("verdicts", [])
        # 定论优先（GLM53F-P1-4）：复核稿不劫持报告展示位
        latest = verdict.canonical_verdict(verdicts)
        from research import runs as runs_mod

        return {
            "experiment": detail,
            "report": None if latest is None else latest.get("report"),
            "runs": runs_mod.list_runs(self.db, experiment_id),
        }

    def append_experiment_to_topic(self, *, experiment_id: str, topic_id: str,
                                   session_id: str) -> dict:
        """把已创建实验改挂到另一个课题（归属修正）。

        仅允许实验尚未开跑（status=queued）时移动——开跑后的血缘冻结。
        （详设 §6.7 服务面条目；append-only 触发器已将 topic_id 放行，
        归属不是证据内容。）
        """
        exp = lifecycle.require_experiment(self.db, experiment_id)
        if exp["status"] != "queued":
            raise ResearchError(
                f"only queued experiments can move topics (status={exp['status']})"
            )
        if exp["topic_id"] == topic_id:
            return exp
        topics.require_open_topic(self.db, topic_id)
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            target = conn.execute(
                "SELECT status FROM research_topics WHERE id = ?", (topic_id,)
            ).fetchone()
            if target is None or target["status"] != "open":
                raise ResearchError(f"target topic is not open: {topic_id}")
            linked = conn.execute(
                "SELECT protocol_cell_id FROM research_experiment_protocol_links WHERE experiment_id = ?",
                (experiment_id,),
            ).fetchone()
            if linked is not None:
                raise ResearchError(
                    "linked experiments cannot move to a different topic; "
                    "create a new experiment under a compatible protocol cell"
                )
            planned = conn.execute(
                "SELECT 1 FROM research_charters WHERE topic_id = ? LIMIT 1", (topic_id,)
            ).fetchone()
            if planned is not None:
                raise ResearchError(
                    "unlinked experiments cannot move into a planned topic; "
                    "create and link a protocol cell instead"
                )
            cur = conn.execute(
                "UPDATE research_experiments SET topic_id = ? "
                "WHERE id = ? AND status = 'queued' AND topic_id = ?",
                (topic_id, experiment_id, exp["topic_id"]),
            )
            if int(cur.rowcount or 0) != 1:
                raise ResearchError(
                    f"experiment {experiment_id} move lost the race; "
                    "status or topic changed concurrently"
                )
        return lifecycle.get_experiment(self.db, experiment_id)

    def rerun_experiment(self, *, experiment_id: str, session_id: str,
                         auto_queue: bool = True) -> dict:
        """复现（详设 §6.4.1）：同 spec 同 attempt_index、不计尝试计数。"""
        exp = experiments.rerun_experiment(
            self.db, experiment_id=experiment_id, session_id=session_id
        )
        if auto_queue and self.worker is not None:
            self.worker.submit(exp["id"])
        return exp

    def confirm_verdict(
        self, *, experiment_id: str, final_verdict: str, reasoning: str, session_id: str,
    ) -> dict:
        result = verdict.confirm_verdict(
            self.db, experiment_id=experiment_id, final_verdict=final_verdict,
            reasoning=reasoning, session_id=session_id,
        )
        exp = lifecycle.get_experiment(self.db, experiment_id)
        if exp is not None:
            self._materialize(exp["topic_id"])
        return result

    # ------------------------------------------------------------------
    # 目录与台账查询
    # ------------------------------------------------------------------
    def list_modules(self, slot: str | None = None) -> list[dict]:
        return [
            {
                "key": s.key, "slot": s.slot, "kind": s.kind,
                "description": s.description, "params_schema": s.params_schema,
            }
            for s in self.registry.list(slot=slot)
        ]

    def list_evaluations(self) -> list[dict]:
        from research import evaluations

        return evaluations.list_evaluations()

    def get_strategy_version(self, version_id: str) -> dict | None:
        from portfolio import library
        from research.performance import decorate_strategy_version

        return decorate_strategy_version(self.db, library.get_version(self.db, version_id))

    def list_library(self) -> dict:
        from portfolio.seed import list_library

        payload = list_library(self.db)
        for strategy in payload["strategies"]:
            for index, version in enumerate(strategy["versions"]):
                detail = self.get_strategy_version(version["id"]) or {}
                strategy["versions"][index] = {
                    **version,
                    "performance_grade": detail.get("performance_grade", "unknown"),
                    "research_candidate": detail.get("research_candidate", False),
                    "production_ready": False,
                }
        return payload

    def search_ledger(
        self, *, subject_key: str | None = None, topic_id: str | None = None,
        final_verdict: str | None = None, include_archived: bool = False,
    ) -> list[dict]:
        """台账检索（全员只读开放：含他人失败实验）。"""
        exps = lifecycle.list_experiments(
            self.db, topic_id=topic_id, subject_key=subject_key,
            include_archived=include_archived,
        )
        out = []
        for exp in exps:
            latest = verdict.latest_verdict(self.db, exp["id"])
            if final_verdict and (latest is None or latest["final_verdict"] != final_verdict):
                continue
            out.append({
                "id": exp["id"], "title": exp["title"], "topic_id": exp["topic_id"],
                "evaluation_module": exp["evaluation_module"],
                "spec": loads(exp.get("spec_json"), {}),
                "parent_experiment_id": exp.get("parent_experiment_id"),
                "subject_key": exp["subject_key"], "status": exp["status"],
                "attempt_index": exp["attempt_index"],
                "final_verdict": None if latest is None else latest["final_verdict"],
                "suggested_verdict": None if latest is None else latest["suggested_verdict"],
                "warnings": [] if latest is None else latest["warnings"],
                "created_at": exp["created_at"],
                # R22B-F9：检索面缺两项关键上下文——"这条结论是样本外验证过的吗"
                # 与"这是复现还是一次新尝试"。工具文档要求 AI"先读台账再提假设"，
                # 而它此前只能逐条 get_experiment 才看得到 holdout_touched；
                # is_reproduction 两处模板都没出现（跨线复现会被当成新尝试读）。
                "holdout_touched": bool(exp.get("holdout_touched")),
                "is_reproduction": bool(exp.get("is_reproduction")),
                "error": exp.get("error"),
                "performance_grade": (
                    None if latest is None else (latest.get("evidence") or {}).get("performance_grade")
                ),
                "performance_grade_a": (
                    None if latest is None else (latest.get("evidence") or {}).get("performance_grade_a")
                ),
                "performance_grade_b": (
                    None if latest is None else (latest.get("evidence") or {}).get("performance_grade_b")
                ),
                "experiment_summary": (
                    None if latest is None else (latest.get("evidence") or {}).get("experiment_summary")
                ),
                "actual_positions": (
                    None if latest is None else (latest.get("evidence") or {}).get("actual_positions")
                ),
                "average_exposure": (
                    None if latest is None else (latest.get("evidence") or {}).get("average_exposure")
                ),
            })
        return out

    def strategy_line(self, subject_key: str) -> dict:
        """一条研究线的全部实验（含失败）与显著性折扣上下文。

        attempt_count 排除复现 run（GLM53F-P2-6：is_reproduction 不计入
        后续尝试计数，与 experiments.py 的 attempt_index 口径一致——否则
        rerun 多次后显著性折扣上下文虚高）。
        """
        exps = lifecycle.list_experiments(self.db, subject_key=subject_key, include_archived=True)
        return {
            "subject_key": subject_key,
            "attempt_count": len([
                e for e in exps
                if e["status"] != "rejected_intake" and not e.get("is_reproduction")
            ]),
            "experiments": [e["id"] for e in exps],
        }

    def promote_to_library(self, *, experiment_id: str, strategy_id: str,
                           session_id: str, name: str = "") -> dict:
        """实验产物晋升入策略库（决策 8：唯一的门在入库——必须完整实验血缘）。

        规则：实验必须已 verdicted 且 final_verdict=confirmed；
        版本带 parent_version_id（其 diff 的基准）+ experiment_id 血缘。
        入会话不设 human 门（2026-09-24 用户决策：AI 全流程闭环自动晋升
        ——提议→跑→confirm→晋升；K3-R2-注记-3 的疑虑由血缘门
        verdicted+confirmed 承担）。
        """
        from portfolio import library
        from portfolio import service as portfolio_service
        from research import verdict as verdict_mod

        exp = lifecycle.require_experiment(self.db, experiment_id)
        if exp["status"] != "verdicted":
            raise ResearchError(f"only verdicted experiments can be promoted (status={exp['status']})")
        latest = verdict_mod.latest_verdict(self.db, experiment_id)
        if latest is None or latest["final_verdict"] != "confirmed":
            raise ResearchError(
                "promotion requires final_verdict=confirmed (the gate lives at library entry)"
            )
        if exp["evaluation_module"] != "portfolio_backtest@1":
            raise ResearchError("promotion currently supports portfolio_backtest experiments only")
        spec = loads(exp.get("spec_json"), {})
        base_ref = str(spec.get("base") or "")
        config, _yaml = portfolio_service.resolve_experiment_config(
            self.db, base_version_id=base_ref, diff=spec.get("diff") or [],
            registry=self.registry, new_name=strategy_id,
            allow_retired=True,  # 晋升既有实验不是"新引用"
        )
        library.ensure_strategy(
            self.db, strategy_id, name=name or strategy_id,
            description=f"晋升自实验 {experiment_id}", created_by="experiment",
        )
        version = library.add_version(
            self.db, strategy_id, config, created_by="experiment",
            experiment_id=experiment_id, parent_version_id=base_ref,
        )
        return version

    # ------------------------------------------------------------------
    # 治理
    # ------------------------------------------------------------------
    def propose_module(self, *, session_id: str, slot: str, name: str, version: int,
                       kind: str, source: str, params_schema: dict | None = None) -> dict:
        draft = modules.propose_module(
            self.db, session_id=session_id, slot=slot, name=name, version=version,
            kind=kind, source=source, params_schema=params_schema,
        )
        if draft["status"] == "reviewed":
            modules.load_reviewed_modules(self.db, self.registry)
        return draft

    def retire_module(self, *, draft_id: str, session_id: str) -> dict:
        return modules.retire_module(self.db, draft_id=draft_id, session_id=session_id)

    def recompute_campaign(self, *, old_module_ref: str, new_module_ref: str,
                           session_id: str, limit: int | None = None) -> dict:
        """批量复核（§6.6.7）：仅 human session 可发起（治理动作）。"""
        from research.recompute import recompute_campaign as _campaign

        sessions.require_human_session(self.db, session_id)
        return _campaign(
            self.db, old_module_ref=old_module_ref, new_module_ref=new_module_ref,
            registry=self.registry, market_db=self.market_db,
            session_id=session_id, limit=limit,
            # 物化根必须与服务面一致——否则复核产物落到
            # 全局默认目录，而不是服务配置的 topics_dir
            topics_dir=self.topics_dir,
        )

    def grant_holdout(self, *, session_id: str, purpose: str,
                      experiment_id: str | None = None) -> dict:
        """holdout 放行（仅 human session；触碰必留痕 + 计数）。"""
        return holdout.grant_token(
            self.db, session_id=session_id, purpose=purpose, experiment_id=experiment_id
        )

    def stale_experiments(self, days: int = 7) -> list[dict]:
        return lifecycle.list_stale_evaluating(self.db, days=days)

    # ------------------------------------------------------------------
    def _materialize(self, topic_id: str) -> None:
        """课题文件夹物化（失败不阻断主流程——文件夹可由 DB 再生成）。"""
        try:
            from research.topic_files import materialize_topic

            materialize_topic(self.db, topic_id, root=self.topics_dir)
        except Exception as exc:
            import logging

            logging.getLogger(__name__).warning("topic materialize failed: %s", exc)
