from fastapi import APIRouter, Request

from ..config import DEFAULT_RPM, DEFAULT_TOK_LIMIT

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post("/team")
async def eval_create_team(request: Request):
    from ..main import store
    body = await request.json()
    team_id = body.get("team_id", "eval_team")
    tok_limit = body.get("tok_limit", DEFAULT_TOK_LIMIT)
    rpm = body.get("rpm", DEFAULT_RPM)

    existing = await store.get_team(team_id)
    if not existing:
        await store.create_team(team_id, tok_limit=tok_limit)
    key_info = await store.issue_key(team_id, rpm=rpm)
    team = await store.get_team(team_id)
    return {"team": team, "key": key_info}


@router.get("/providers")
async def eval_providers():
    return {
        "providers": ["openai", "gemini", "mock"],
        "models": {
            "openai": ["gpt-4o", "gpt-4o-mini", "gpt-3.5-turbo"],
            "gemini": ["gemini-1.5-flash", "gemini-1.5-pro", "gemini-2.0-flash"],
        },
    }
