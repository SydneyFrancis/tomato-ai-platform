from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from fastapi import FastAPI

from .config import Settings
from .redis_store import Store
from .refund_agent import RefundAgent

settings = Settings()
store: Store = None  # type: ignore[assignment]
refund_agent: RefundAgent = None  # type: ignore[assignment]


@asynccontextmanager
async def lifespan(app: FastAPI):
    global store, refund_agent
    rdb = aioredis.from_url(settings.redis_url, decode_responses=True)
    store = Store(rdb)
    refund_agent = RefundAgent(rdb)
    yield
    await rdb.aclose()


app = FastAPI(title="Tomato Platform", lifespan=lifespan)

from .routes.teams import router as teams_router
from .routes.keys import router as keys_router
from .routes.budgets import router as budgets_router
from .routes.pricing import router as pricing_router
from .routes.prompts import router as prompts_router
from .routes.dashboard import router as dashboard_router
from .routes.eval import router as eval_router
from .routes.refunds import router as refunds_router
from .routes.datasets import router as datasets_router
from .routes.eval_runs import router as eval_runs_router

app.include_router(teams_router)
app.include_router(keys_router)
app.include_router(budgets_router)
app.include_router(pricing_router)
app.include_router(prompts_router)
app.include_router(dashboard_router)
app.include_router(eval_router)
app.include_router(refunds_router)
app.include_router(datasets_router)
app.include_router(eval_runs_router)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "platform"}
