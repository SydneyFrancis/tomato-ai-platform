from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from ..auth import require_test_hooks
from ..config import DEFAULT_INR_LIMIT, DEFAULT_TOK_LIMIT, MICRO_INR
from ..deps import get_keys, get_teams
from ..stores import KeyStore, TeamStore

# Higher than for a normal key, so that a whole test suite can run on one key.
EVAL_RPM = 600

router = APIRouter(prefix="/api/eval", tags=["eval"], dependencies=[Depends(require_test_hooks)])


class EvalTeam(BaseModel):
    name: str = ""
    rpm: int = Field(EVAL_RPM, ge=0)
    tok_limit: int = Field(DEFAULT_TOK_LIMIT, ge=0)
    budget_inr: float = Field(DEFAULT_INR_LIMIT, ge=0)
    blocked_topics: list[str] = []


async def eval_team(request: Request) -> EvalTeam:
    """The body may be missing, and needs no content type."""
    try:
        return EvalTeam.model_validate_json(await request.body() or b"{}")
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_url=False, include_context=False, include_input=False)) from exc


@router.post("/team")
async def eval_create_team(
    body: EvalTeam = Depends(eval_team),
    teams: TeamStore = Depends(get_teams),
    api_keys: KeyStore = Depends(get_keys),
):
    """Create a new team and issue its first key."""
    team = await teams.create_team(
        body.name, tok_limit=body.tok_limit, inr_limit_micro=int(body.budget_inr * MICRO_INR),
    )
    if body.blocked_topics:
        await teams.set_blocked_topics(team["tenant_id"], body.blocked_topics)
    key_data = await api_keys.issue_key(team["tenant_id"], rpm=body.rpm)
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
