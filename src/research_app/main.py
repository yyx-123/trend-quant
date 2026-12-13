"""独立本地投研应用：只装配 ResearchService/Worker 与研究 Web。"""

from __future__ import annotations

from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from core import env
from core.paths import (
    dotenv_path,
    research_market_db_path,
    research_topics_dir,
    resolve_project_path,
    web_dir,
)
from core.paths import (
    research_db_path as default_research_db_path,
)
from data.storage.db import Database
from research.api import ResearchService
from research.bootstrap import (
    initialize_research_id_seq,
    seed_research_library,
    validate_research_db_path,
)
from research.modules import load_reviewed_modules
from research.worker import ResearchWorker
from strategy_runtime import fresh_registry, register_builtin_modules

load_dotenv(dotenv_path())


def create_research_app(
    *,
    db_path=None,
    market_db_path=None,
    topics_dir=None,
    start_worker: bool = True,
    immutable: bool | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        research_path = validate_research_db_path(
            resolve_project_path(db_path or default_research_db_path())
        )
        market_path = resolve_project_path(market_db_path or research_market_db_path())
        materialize_dir = resolve_project_path(topics_dir or research_topics_dir())
        use_immutable = env.research_market_immutable() if immutable is None else bool(immutable)
        research_db = Database(research_path, schema_profile="research")
        initialize_research_id_seq(research_db)
        market_db = Database(
            market_path,
            schema_profile="market_snapshot",
            readonly=True,
            immutable=use_immutable,
        )
        registry = fresh_registry()
        register_builtin_modules(registry)
        load_reviewed_modules(research_db, registry)
        seed_research_library(research_db, registry)
        worker = None
        if start_worker and not env.scheduler_disabled():
            worker = ResearchWorker(
                research_db, market_db=market_db, registry=registry, max_workers=2
            )
            worker.submit_all_queued()
            worker.start()
        service = ResearchService(
            research_db,
            market_db=market_db,
            registry=registry,
            worker=worker,
            topics_dir=materialize_dir,
        )
        application.state.research_db = research_db
        application.state.market_db = market_db
        application.state.research_worker = worker
        application.state.research_service = service
        try:
            yield
        finally:
            if worker is not None:
                worker.stop()

    application = FastAPI(title="Trend Quant Research", version="1.0.0", lifespan=lifespan)
    application.state.research_enabled = True
    application.state.asset_version = "research-1"
    application.add_middleware(GZipMiddleware, minimum_size=1000)
    static_dir = web_dir() / "static"
    if static_dir.exists():
        application.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    from app.routers import research_ledger

    application.include_router(research_ledger.router)

    async def root():
        return RedirectResponse(url="/research-ledger")

    application.add_api_route("/", root, methods=["GET"], include_in_schema=False)
    return application


app = create_research_app()
