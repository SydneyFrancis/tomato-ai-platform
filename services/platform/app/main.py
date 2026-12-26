import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .alerts import run_alert_worker, run_anomaly_worker
from .auth import block_cross_site_changes
from .config import Settings
from .database import connect
from .deps import Services
from .ledger import run_usage_worker
from .resolution_agent import RefundResolutionAgent
from .routes import (
    auth, budgets, dashboard, datasets, eval as eval_hooks, eval_runs, experiments, keys, members,
    playground, pricing, prompts, refunds, resolution, teams, users,
)

ROUTERS = [module.router for module in (
    resolution, auth, users, teams, members, keys, budgets, pricing, prompts, playground, dashboard,
    eval_hooks, refunds, datasets, eval_runs, experiments,
)]

log = logging.getLogger(__name__)

settings = Settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with connect(settings.database_url, settings.redis_url) as (session_factory, rdb):
        services = app.state.services = Services.create(settings, session_factory, rdb)
        log.info("syncing Postgres -> Redis cache")
        await services.sync_to_redis()
        workers = [asyncio.create_task(work) for work in (
            run_usage_worker(rdb, services.teams),
            run_alert_worker(rdb, settings, services.users),
            run_anomaly_worker(rdb, settings, services.users),
        )]
        app.state.agent = None
        if settings.agent_api_key:
            app.state.agent = RefundResolutionAgent(
                services.orders, services.teams, services.refund_agent,
                settings.gateway_url, settings.agent_api_key, settings.agent_model,
            )
            log.info("refund resolution agent enabled (model=%s)", settings.agent_model)
        log.info("platform ready (sqlalchemy + asyncpg + redis)")
        yield
        if app.state.agent:
            await app.state.agent.close()
        for worker in workers:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker


app = FastAPI(title="Tomato Platform", lifespan=lifespan)
app.middleware("http")(block_cross_site_changes)

for router in ROUTERS:
    app.include_router(router)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "platform"}
