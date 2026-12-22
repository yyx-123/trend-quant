"""只读实验证据分节、cursor 分页、内容 hash 与服务读取回执。"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from pathlib import Path
import json
from datetime import datetime, timezone

from research import experiments, lifecycle, runs as runs_mod, verdict
from research.ledger import loads

PROJECTION_VERSION = "research_evidence.v2"


def _signing_key(db) -> tuple[bytes, str]:
    digest = hashlib.sha256(str(db.db_path).encode("utf-8")).hexdigest()[:12]
    path = Path(db.db_path).parent / f".evidence-signing-{digest}.key"
    try:
        key = path.read_bytes()
    except FileNotFoundError:
        if getattr(db, "readonly", False):
            raise RuntimeError(
                "evidence signing key is not initialized; initialize through the writable research service"
            )
        key = secrets.token_bytes(32)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(key)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                path.chmod(0o600)
            except OSError:
                pass
        except FileExistsError:
            key = path.read_bytes()
    if len(key) != 32:
        raise RuntimeError(f"invalid evidence signing key file: {path}")
    return key, hashlib.sha256(key).hexdigest()[:16]


def ensure_evidence_signing_key(db) -> str:
    """可写 ResearchService bootstrap 的显式初始化；不修改证据数据库。"""
    _key, key_id = _signing_key(db)
    return key_id
EXPERIMENT_SECTIONS = (
    "spec", "verdict", "evidence", "warnings", "report", "runs",
    "fills", "orders", "unfilled", "positions", "nav", "gate_log",
)
RUN_SECTIONS = (
    "spec", "runs", "fills", "orders", "unfilled", "positions", "nav", "gate_log",
)


def canonicalize(value, key=None):
    if isinstance(value, dict):
        return {str(k): canonicalize(v, str(k)) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        items = [canonicalize(v) for v in value]
        if key == "horizons":
            items = list({repr(v): v for v in items}.values())
            return sorted(items, key=repr)
        return items
    return value


def canonical_bytes(value) -> bytes:
    return json.dumps(
        canonicalize(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str,
    ).encode("utf-8")


def content_hash(value, projection_version: str | None = None) -> str:
    version = projection_version or PROJECTION_VERSION
    return hashlib.sha256(canonical_bytes({
        "projection_version": version, "content": value,
    })).hexdigest()


class EvidenceService:
    def __init__(self, db) -> None:
        self.db = db
        if not getattr(db, "readonly", False):
            ensure_evidence_signing_key(db)

    def _latest(self, experiment_id):
        return verdict.canonical_verdict(verdict.list_verdicts(self.db, experiment_id))

    def _engine_run_ids(self, experiment_id):
        return [
            str(row["engine_run_id"]) for row in runs_mod.list_runs(self.db, experiment_id)
            if row.get("engine_run_id")
        ]

    @staticmethod
    def _run_rows(db, run_id, section):
        from engine.store import EngineStore

        loaders = {
            "fills": EngineStore.load_fills,
            "orders": EngineStore.load_orders,
            "unfilled": EngineStore.load_unfilled,
            "positions": EngineStore.load_positions,
            "nav": EngineStore.load_nav,
            "gate_log": EngineStore.load_gate_log,
        }
        return loaders[section](db, run_id)

    def _experiment_section(self, experiment_id, section):
        experiment = experiments.get_experiment_detail(self.db, experiment_id)
        if experiment is None:
            raise ValueError(f"experiment not found: {experiment_id}")
        latest = self._latest(experiment_id)
        if section == "spec":
            excluded = {"verdicts", "protocol_link"}
            return {k: v for k, v in experiment.items() if k not in excluded}
        if section == "verdict":
            excluded = {
                "baseline_json", "evidence_json", "warnings_json", "report_json",
                "baseline", "evidence", "warnings", "report",
            }
            return {k: v for k, v in (latest or {}).items() if k not in excluded}
        if section == "evidence":
            return (latest or {}).get("evidence") or {}
        if section == "warnings":
            return (latest or {}).get("warnings") or []
        if section == "report":
            return (latest or {}).get("report") or {}
        if section == "runs":
            return runs_mod.list_runs(self.db, experiment_id)
        if section == "gate_log":
            out = []
            for run_id in self._engine_run_ids(experiment_id):
                out.extend(self._run_rows(self.db, run_id, "gate_log"))
            return out
        out = []
        for run_id in self._engine_run_ids(experiment_id):
            out.extend(self._run_rows(self.db, run_id, section))
        return out

    def _run_section(self, run_id, section):
        from engine.store import EngineStore

        run = EngineStore.get_run(self.db, run_id)
        if run is None:
            raise ValueError(f"engine run not found: {run_id}")
        if section in ("spec", "runs"):
            return run
        if section == "gate_log":
            return self._run_rows(self.db, run_id, "gate_log")
        return self._run_rows(self.db, run_id, section)

    def _experiment_for_run(self, run_id):
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT experiment_id FROM research_runs WHERE engine_run_id=? ORDER BY id LIMIT 1",
                (run_id,),
            ).fetchone()
        return row["experiment_id"] if row else None

    def get_evidence_manifest(self, experiment_id: str) -> dict:
        sections = []
        for section in EXPERIMENT_SECTIONS:
            content = self._experiment_section(experiment_id, section)
            sections.append({
                "section": section, "size": len(canonical_bytes(content)),
                "source_evidence_hash": content_hash(content),
                "locator": {"experiment_id": experiment_id, "section": section},
            })
        return {
            "experiment_id": experiment_id, "projection_version": PROJECTION_VERSION,
            "sections": sections,
        }

    @staticmethod
    def _cursor(value):
        if value in (None, ""):
            return 0
        try:
            cursor = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid evidence cursor: {value!r}") from exc
        if cursor < 0:
            raise ValueError("evidence cursor must be non-negative")
        return cursor

    def _page(self, *, experiment_id, run_id, section, cursor, limit, content):
        cursor = self._cursor(cursor)
        limit = int(limit)
        if limit < 1 or limit > 1000:
            raise ValueError("evidence limit must be 1..1000")
        source_hash = content_hash(content)
        next_cursor = None
        page_content = content
        if isinstance(content, list):
            if cursor > len(content):
                raise ValueError("evidence cursor is past end of section")
            page_content = content[cursor:cursor + limit]
            if cursor + limit < len(content):
                next_cursor = str(cursor + limit)
        elif cursor:
            raise ValueError("cursor pagination is only valid for array sections")
        request = {
            "experiment_id": experiment_id, "run_id": run_id, "section": section,
            "cursor": None if cursor == 0 else str(cursor), "limit": limit,
            "projection_version": PROJECTION_VERSION,
        }
        returned_hash = content_hash(page_content)
        receipt = {
            **request, "source_evidence_hash": source_hash,
            "returned_content_hash": returned_hash,
            "request_hash": content_hash(request),
            "issued_at": datetime.now(timezone.utc).isoformat(),
            "issuer": "evidence_service",
        }
        _key, receipt["key_id"] = _signing_key(self.db)
        receipt["signature"] = self._sign(receipt)
        return {
            **request, "content": page_content, "next_cursor": next_cursor,
            "source_evidence_hash": source_hash, "returned_content_hash": returned_hash,
            "receipt": receipt,
        }

    def get_experiment_evidence(self, experiment_id, section, cursor=None, limit=100):
        if section not in EXPERIMENT_SECTIONS:
            raise ValueError(f"unknown experiment evidence section: {section}")
        return self._page(
            experiment_id=experiment_id, run_id=None, section=section,
            cursor=cursor, limit=limit,
            content=self._experiment_section(experiment_id, section),
        )

    def get_run_evidence(self, run_id, section, cursor=None, limit=100):
        if section not in RUN_SECTIONS:
            raise ValueError(f"unknown run evidence section: {section}")
        return self._page(
            experiment_id=self._experiment_for_run(run_id), run_id=run_id,
            section=section, cursor=cursor, limit=limit,
            content=self._run_section(run_id, section),
        )

    def verify_receipt(self, receipt: dict) -> bool:
        if not isinstance(receipt, dict) or receipt.get("issuer") != "evidence_service":
            raise ValueError("invalid evidence receipt issuer")
        if receipt.get("projection_version") != PROJECTION_VERSION:
            raise ValueError("stale evidence receipt projection")
        expected_signature = self._sign({k: v for k, v in receipt.items() if k != "signature"})
        if not hmac.compare_digest(str(receipt.get("signature") or ""), expected_signature):
            raise ValueError("evidence receipt signature mismatch")
        try:
            issued = datetime.fromisoformat(str(receipt.get("issued_at") or ""))
        except ValueError as exc:
            raise ValueError("evidence receipt issued_at is invalid") from exc
        if issued.tzinfo is None:
            raise ValueError("evidence receipt issued_at must be timezone-aware")
        if receipt.get("run_id"):
            page = self.get_run_evidence(
                receipt["run_id"], receipt["section"], receipt.get("cursor"), receipt.get("limit", 100)
            )
        else:
            page = self.get_experiment_evidence(
                receipt.get("experiment_id"), receipt.get("section"),
                receipt.get("cursor"), receipt.get("limit", 100),
            )
        expected = page["receipt"]
        for key in (
            "experiment_id", "run_id", "section", "cursor", "limit",
            "source_evidence_hash", "returned_content_hash", "request_hash",
        ):
            if receipt.get(key) != expected.get(key):
                raise ValueError(f"evidence receipt {key} hash/locator mismatch")
        return True

    def _sign(self, receipt: dict) -> str:
        key, key_id = _signing_key(self.db)
        if receipt.get("key_id") != key_id:
            raise ValueError("evidence receipt signing key id mismatch")
        return hmac.new(key, canonical_bytes(receipt), hashlib.sha256).hexdigest()

    def project_experiment(self, experiment_id: str, *, current: bool = False) -> dict:
        detail = experiments.get_experiment_detail(self.db, experiment_id)
        if detail is None:
            raise ValueError(f"experiment not found: {experiment_id}")
        latest = self._latest(experiment_id) or {}
        evidence = latest.get("evidence") or {}
        report = latest.get("report") or {}
        run_rows = runs_mod.list_runs(self.db, experiment_id)
        run_ids = [r["engine_run_id"] for r in run_rows if r.get("engine_run_id")]
        full_source = {
            "spec": detail.get("spec") or {}, "baseline": latest.get("baseline") or {},
            "evidence": evidence, "report": report,
        }
        config_yaml = report.get("resolved_config_yaml") or ""
        out = {
            "id": experiment_id,
            "experiment_id": experiment_id, "title": detail.get("title"),
            "hypothesis": detail.get("hypothesis"),
            "evaluation_module": detail.get("evaluation_module"),
            "subject_key": detail.get("subject_key"),
            "parent_experiment_id": detail.get("parent_experiment_id"),
            "status": detail.get("status"),
            "suggested_verdict": latest.get("suggested_verdict"),
            "final_verdict": latest.get("final_verdict"),
            "performance_grade": evidence.get("performance_grade", "unknown"),
            "performance_grade_a": evidence.get("performance_grade_a"),
            "performance_grade_b": evidence.get("performance_grade_b"),
            "experiment_summary": evidence.get("experiment_summary"),
            "actual_positions": evidence.get("actual_positions"),
            "average_exposure": evidence.get("average_exposure"),
            "fee_total": evidence.get("fee_total"),
            "run_ids": run_ids, "is_reproduction": bool(detail.get("is_reproduction")),
            "holdout_touched": bool(detail.get("holdout_touched")),
            "attempt_index": detail.get("attempt_index"), "error": detail.get("error"),
            "warnings": list(latest.get("warnings") or [])[:20],
            "spec_hash": content_hash(detail.get("spec") or {}),
            "config_hash": content_hash(config_yaml),
            "data_version": self._data_version(run_ids),
            "source_evidence_hash": content_hash(full_source),
            "detail_locator": {"experiment_id": experiment_id, "sections": list(EXPERIMENT_SECTIONS)},
        }
        if current:
            trimmed_evidence = {
                k: v for k, v in evidence.items()
                if not k.startswith("position_count_series")
            }
            core_report = {
                k: v for k, v in report.items()
                if k not in ("full_run_report", "evidence", "warnings")
            }
            out.update({
                "spec": detail.get("spec") or {},
                "planned_actual": {"planned": 1, "actual": len(run_rows)},
                "evidence": trimmed_evidence, "report": core_report,
                "run_rows": run_rows,
            })
        return out

    def _data_version(self, run_ids):
        if not run_ids:
            return None
        from engine.store import EngineStore

        run = EngineStore.get_run(self.db, run_ids[0])
        return run.get("data_version") if run else None
