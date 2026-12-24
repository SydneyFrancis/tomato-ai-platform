"""Reference agent endpoint — refund resolution via tool-calling LLM."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/agent", tags=["agent"])


class AgentRequest(BaseModel):
    message: str
    tenant_id: int


@router.post("/chat")
async def agent_chat(body: AgentRequest, request: Request):
    agent = getattr(request.app.state, "agent", None)
    if agent is None:
        raise HTTPException(503, "Agent not configured — set TOMATO_AGENT_API_KEY")
    result = await agent.chat(body.message, body.tenant_id)
    return result
