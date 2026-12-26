"""Prompt playground: proxies chat completions to the AI service
so users can test prompts from the admin UI."""
from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_tenant
from ..config import Settings
from ..deps import get_settings
from ..roles import READ, Session

router = APIRouter(prefix="/api/playground", tags=["playground"])


class PlaygroundRequest(BaseModel):
    model: str = "auto"
    messages: list[dict]
    max_tokens: int = 512


@router.post("/completions")
async def playground_completions(
    body: PlaygroundRequest,
    session: Session = Depends(require_tenant(READ)),
    settings: Settings = Depends(get_settings),
):
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            f"{settings.ai_service_url}/v1/chat/completions",
            json=body.model_dump(),
            headers={"X-Tomato-Tenant": str(session.tenant_id), "X-Tomato-Internal-Token": settings.internal_token},
        )

    if resp.status_code >= 400:
        try:
            err = resp.json()
        except Exception:
            err = {"error": {"message": resp.text}}
        raise HTTPException(resp.status_code, err.get("error", {}).get("message", resp.text))

    return resp.json()
