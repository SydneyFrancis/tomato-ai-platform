"""Prompt playground: proxies chat completions to the AI service
so users can test prompts from the admin UI."""
from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..auth import require_tenant
from ..roles import READ, Session

router = APIRouter(prefix="/api/playground", tags=["playground"])

AI_SERVICE_URL = "http://ai-service:8000"


class PlaygroundRequest(BaseModel):
    model: str = "auto"
    messages: list[dict]
    max_tokens: int = 512


@router.post("/completions")
async def playground_completions(
    body: PlaygroundRequest,
    request: Request,
    session: Session = Depends(require_tenant(READ)),
):
    settings = request.app.state.services.settings
    headers = {}
    if settings.internal_token:
        headers["X-Tomato-Internal-Token"] = settings.internal_token
    headers["X-Tomato-Tenant-Id"] = str(session.tenant_id)

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            f"{AI_SERVICE_URL}/v1/chat/completions",
            json={
                "model": body.model,
                "messages": body.messages,
                "max_tokens": body.max_tokens,
            },
            headers=headers,
        )

    if resp.status_code >= 400:
        try:
            err = resp.json()
        except Exception:
            err = {"error": {"message": resp.text}}
        raise HTTPException(resp.status_code, err.get("error", {}).get("message", resp.text))

    return resp.json()
