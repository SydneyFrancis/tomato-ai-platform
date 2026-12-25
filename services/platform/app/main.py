import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .resolution_agent import RefundResolutionAgent
from .alerts import run_alert_worker, run_anomaly_worker
from .auth import block_cross_site_changes
from .config import Settings
from .database import connect
from .deps import Services
from .routes.resolution import router as agent_router
from .routes.auth import router as auth_router
from .routes.budgets import router as budgets_router
from .routes.dashboard import router as dashboard_router
from .routes.datasets import router as datasets_router
from .routes.eval import router as eval_router
from .routes.eval_runs import router as eval_runs_router
from .routes.keys import router as keys_router
from .routes.members import router as members_router
from .routes.pricing import router as pricing_router
from .routes.playground import router as playground_router
from .routes.prompts import router as prompts_router
from .routes.refunds import router as refunds_router
from .routes.teams import router as teams_router
from .routes.users import router as users_router

log = logging.getLogger(__name__)

settings = Settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with connect(settings.database_url, settings.redis_url) as (session_factory, rdb):
        app.state.services = Services.create(settings, session_factory, rdb)
        log.info("syncing Postgres -> Redis cache")
        await app.state.services.store.sync_all_to_redis()
        shutdown = asyncio.Event()
        alert_task = asyncio.create_task(
            run_alert_worker(rdb, settings, app.state.services.users, shutdown=shutdown),
        )
        anomaly_task = asyncio.create_task(
            run_anomaly_worker(rdb, settings, app.state.services.users, shutdown=shutdown),
        )
        if settings.agent_api_key:
            app.state.agent = RefundResolutionAgent(
                app.state.services.store, settings.gateway_url,
                settings.agent_api_key, settings.agent_model,
            )
            log.info("refund resolution agent enabled (model=%s)", settings.agent_model)
        log.info("platform ready (sqlalchemy + asyncpg + redis)")
        yield
        if hasattr(app.state, "agent"):
            await app.state.agent.close()
        shutdown.set()
        alert_task.cancel()
        anomaly_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await alert_task
        with contextlib.suppress(asyncio.CancelledError):
            await anomaly_task


app = FastAPI(title="Tomato Platform", lifespan=lifespan)
app.middleware("http")(block_cross_site_changes)

app.include_router(agent_router)
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(teams_router)
app.include_router(members_router)
app.include_router(keys_router)
app.include_router(budgets_router)
app.include_router(pricing_router)
app.include_router(prompts_router)
app.include_router(playground_router)
app.include_router(dashboard_router)
app.include_router(eval_router)
app.include_router(refunds_router)
app.include_router(datasets_router)
app.include_router(eval_runs_router)

if settings.test_hooks:
    from .routes.eval_hooks import router as eval_hooks_router

    app.include_router(eval_hooks_router)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "platform"}
