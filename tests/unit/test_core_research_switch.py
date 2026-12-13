"""核心应用研究/live 开关与同进程工厂隔离测试。"""

from __future__ import annotations

import asyncio

from app import main


def _paths(app):
    # 当前 FastAPI 延迟展开 include_router；OpenAPI 是稳定的完整路由投影。
    return set(app.openapi()["paths"])


def test_create_app_supports_independent_research_states_in_one_process():
    enabled = main.create_app(research_enabled=True, live_list_enabled=False)
    disabled = main.create_app(research_enabled=False, live_list_enabled=False)

    assert "/research-ledger" in _paths(enabled)
    assert "/research-ledger" not in _paths(disabled)
    assert enabled.state.research_enabled is True
    assert disabled.state.research_enabled is False
    assert enabled is not disabled


def _run_lifespan(app, monkeypatch, test_db, *, scheduler_enabled=False):
    captured = {}

    class FakeScheduler:
        def __init__(self, settings=None):
            pass

        def start(self, **kwargs):
            captured.update(kwargs)

        def shutdown(self):
            pass

    class FakeThread:
        def __init__(self, target=None, daemon=None, **kwargs):
            self.target = target

        def start(self):
            pass

    def fake_init_db(*args, **kwargs):
        captured["init_db_kwargs"] = kwargs
        return test_db

    monkeypatch.setattr(main.db_module, "init_db", fake_init_db)
    monkeypatch.setattr(main, "_ensure_builtin_admin", lambda db: None)
    monkeypatch.setattr(main, "SchedulerManager", FakeScheduler)
    monkeypatch.setattr(main.threading, "Thread", FakeThread)
    if scheduler_enabled:
        monkeypatch.delenv("TREND_QUANT_DISABLE_SCHEDULER", raising=False)
    else:
        monkeypatch.setenv("TREND_QUANT_DISABLE_SCHEDULER", "1")

    async def run():
        async with main.lifespan(app):
            pass

    asyncio.run(run())
    return captured


def test_research_service_exists_without_worker_when_scheduler_disabled(
    monkeypatch, test_db
):
    app = main.create_app(research_enabled=True, live_list_enabled=False)
    _run_lifespan(app, monkeypatch, test_db, scheduler_enabled=False)
    assert app.state.research_service is not None
    assert app.state.research_worker is None


def test_disabled_research_has_no_service_or_worker(monkeypatch, test_db):
    app = main.create_app(research_enabled=False, live_list_enabled=False)
    _run_lifespan(app, monkeypatch, test_db, scheduler_enabled=True)
    assert app.state.research_service is None
    assert app.state.research_worker is None


def test_research_enabled_empty_database_boots_with_legacy_profile(tmp_path, monkeypatch):
    db_path = tmp_path / "empty-core.db"
    monkeypatch.setattr(main.db_module, "default_db_path", lambda: db_path)
    monkeypatch.setattr(main, "_ensure_builtin_admin", lambda db: None)
    monkeypatch.setenv("TREND_QUANT_DISABLE_SCHEDULER", "1")
    application = main.create_app(research_enabled=True, live_list_enabled=False)

    async def run():
        async with main.lifespan(application):
            assert application.state.research_service is not None
            assert main.db_module._db_instance.schema_profile == "legacy"

    try:
        asyncio.run(run())
    finally:
        main.db_module.reset_db_instance_for_tests()


def test_core_lifespan_requests_production_schema_profile(monkeypatch, test_db):
    app = main.create_app(research_enabled=False, live_list_enabled=False)
    jobs = _run_lifespan(app, monkeypatch, test_db, scheduler_enabled=False)
    assert jobs["init_db_kwargs"] == {"schema_profile": "production"}


def test_live_job_registration_is_independent_from_research(monkeypatch, test_db):
    app = main.create_app(research_enabled=False, live_list_enabled=True)
    jobs = _run_lifespan(app, monkeypatch, test_db, scheduler_enabled=True)
    assert callable(jobs["live_list_job"])

    disabled = main.create_app(research_enabled=False, live_list_enabled=False)
    jobs = _run_lifespan(disabled, monkeypatch, test_db, scheduler_enabled=True)
    assert jobs["live_list_job"] is None
