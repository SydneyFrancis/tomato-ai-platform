"""Evaluation test hooks — enabled only with TOMATO_TEST_HOOKS=1.

POST /api/eval/team creates a real team with an API key in Postgres and
Redis so the evaluator can immediately call the gateway.
GET /api/eval/providers returns the provider names the chaos header accepts.
"""

import secrets

from fastapi import APIRouter, Request

INR_TO_MICRO = 1_000_000
DEFAULT_RPM = 60
DEFAULT_BUDGET_INR = 100
DEFAULT_TOK_LIMIT = 1_000_000

router = APIRouter(prefix="/api/eval", tags=["eval-hooks"])


@router.post("/team")
async def create_eval_team(request: Request):
    body = await request.json() if await request.body() else {}
    store = request.app.state.services.store

    rpm = body.get("rpm", DEFAULT_RPM)
    budget_inr = body.get("budget_inr", DEFAULT_BUDGET_INR)
    blocked_topics = body.get("blocked_topics", [])

    inr_limit_micro = int(budget_inr * INR_TO_MICRO)

    team = await store.create_team(
        name=f"eval-{secrets.token_hex(4)}",
        tok_limit=DEFAULT_TOK_LIMIT,
        inr_limit_micro=inr_limit_micro,
    )
    tenant_id = team["tenant_id"]

    if blocked_topics:
        await store.set_blocked_topics(tenant_id, blocked_topics)

    key_result = await store.issue_key(tenant_id, rpm=rpm)

    return {"api_key": key_result["api_key"]}


@router.get("/providers")
async def eval_providers(request: Request):
    settings = request.app.state.services.settings
    return {"providers": settings.provider_names}
