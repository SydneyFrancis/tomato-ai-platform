from fastapi import APIRouter, Depends, Request

from ..auth import require_test_hooks
from ..config import DEFAULT_INR_LIMIT, DEFAULT_RPM, DEFAULT_TOK_LIMIT, MICRO_INR
from ..deps import get_keys, get_teams
from ..stores import KeyStore, TeamStore

router = APIRouter(prefix="/api/eval", tags=["eval"], dependencies=[Depends(require_test_hooks)])


@router.post("/team")
async def eval_create_team(request: Request, teams: TeamStore = Depends(get_teams), api_keys: KeyStore = Depends(get_keys)):
    """Create a new team, with an optional name, and issue its first key.

    Every field is optional: name, rpm, tok_limit, budget_inr, blocked_topics.
    """
    body = await request.json()
    budget_inr = body.get("budget_inr", DEFAULT_INR_LIMIT)
    inr_micro = int(budget_inr * MICRO_INR)
    tok_limit = body.get("tok_limit", DEFAULT_TOK_LIMIT)
    team = await teams.create_team(
        str(body.get("name", "")),
        tok_limit=tok_limit,
        inr_limit_micro=inr_micro,
    )
    blocked = body.get("blocked_topics")
    if blocked:
        await teams.set_blocked_topics(team["tenant_id"], blocked)
    key_data = await api_keys.issue_key(team["tenant_id"], rpm=body.get("rpm", DEFAULT_RPM))
    return {"api_key": key_data["api_key"], "team": team, "key": key_data}


@router.get("/providers")
async def eval_providers():
    return {
        "providers": ["openai", "gemini", "groq", "llamacpp", "mock"],
        "models": {
            "openai": ["gpt-4o", "gpt-4o-mini", "gpt-3.5-turbo"],
            "gemini": ["gemini-flash-lite-latest", "gemini-flash-latest", "gemini-3.5-flash-lite"],
            "groq": ["qwen/qwen3.8-27b", "allam-2-7b", "openai/gpt-oss-20b"],
            "llamacpp": ["qwen2.5:0.5b"],
        },
    }
