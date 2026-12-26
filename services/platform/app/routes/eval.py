from fastapi import APIRouter, Depends, Request

from ..auth import require_test_hooks
from ..config import DEFAULT_RPM, DEFAULT_TOK_LIMIT, MICRO_INR
from ..deps import get_store
from ..store import Store

router = APIRouter(prefix="/api/eval", tags=["eval"], dependencies=[Depends(require_test_hooks)])


@router.post("/team")
async def eval_create_team(request: Request, store: Store = Depends(get_store)):
    """Create a new team, with an optional name, and issue its first key.

    Assignment contract: POST /api/eval/team with optional {"rpm", "budget_inr", "blocked_topics"}
    returns {"api_key"}.
    """
    body = await request.json()
    inr_micro = int(body.get("budget_inr", 500) * MICRO_INR)
    team = await store.create_team(
        str(body.get("name", "")),
        tok_limit=body.get("tok_limit", DEFAULT_TOK_LIMIT),
        inr_limit_micro=inr_micro,
    )
    blocked = body.get("blocked_topics")
    if blocked:
        await store.set_blocked_topics(team["tenant_id"], blocked)
    key_data = await store.issue_key(team["tenant_id"], rpm=body.get("rpm", DEFAULT_RPM))
    return {"api_key": key_data["api_key"], "team": team, "key": key_data}


@router.get("/providers")
async def eval_providers():
    return {
        "providers": ["openai", "gemini", "groq", "llamacpp", "ollama", "mock"],
        "models": {
            "openai": ["gpt-4o", "gpt-4o-mini", "gpt-3.5-turbo"],
            "gemini": ["gemini-1.5-flash", "gemini-1.5-pro", "gemini-2.0-flash"],
            "groq": ["llama-3.1-8b-instant", "llama-3.3-70b-versatile", "gemma2-9b-it"],
            "llamacpp": ["qwen2.5-llamacpp"],
            "ollama": ["qwen2.5:0.5b", "qwen2.5:3b"],
        },
    }
