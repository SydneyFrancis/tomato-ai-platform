"""Prompt playground: chat completions through the gateway, as the team of the session."""

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_tenant
from ..config import Settings
from ..deps import get_keys, get_settings
from ..redis_keys import PLATFORM
from ..roles import READ, Session
from ..stores import KeyStore

TIMEOUT_SECONDS = 60

router = APIRouter(prefix="/api/playground", tags=["playground"])


class PlaygroundRequest(BaseModel):
    model: str = "auto"
    messages: list[dict]
    max_tokens: int = 512


@router.post("/completions")
async def playground_completions(
    body: PlaygroundRequest,
    session: Session = Depends(require_tenant(READ)),
    api_keys: KeyStore = Depends(get_keys),
    settings: Settings = Depends(get_settings),
):
    """Limited, charged and traced like every other request of the team."""
    if session.tenant_id == PLATFORM:
        raise HTTPException(400, "Choose a team first: its budget pays for the request")
    api_key = await api_keys.playground_key(session.tenant_id, settings.internal_token)
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
        resp = await client.post(
            f"{settings.gateway_url}/v1/chat/completions",
            json=body.model_dump(),
            headers={"Authorization": f"Bearer {api_key}"},
        )

    if resp.status_code >= 400:
        try:
            err = resp.json()
        except ValueError:
            err = {"error": {"message": resp.text}}
        raise HTTPException(resp.status_code, err.get("error", {}).get("message", resp.text))

    return resp.json()
