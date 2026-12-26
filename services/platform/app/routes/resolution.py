"""Reference agent endpoint: refund resolution by a tool-calling LLM."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..auth import check_team, current_session
from ..deps import get_teams, or_404
from ..roles import ADMIN, WRITE, Session
from ..stores import TeamStore

router = APIRouter(prefix="/api/agent", tags=["agent"])


class AgentRequest(BaseModel):
    message: str
    tenant_id: int


@router.post("/chat")
async def agent_chat(
    body: AgentRequest, request: Request,
    session: Session = Depends(current_session), teams: TeamStore = Depends(get_teams),
):
    """Members can ask. Only someone who may refund in the portal can have the agent do it."""
    check_team(session, WRITE, body.tenant_id)
    or_404(await teams.get_team(body.tenant_id), "Team not found")
    agent = request.app.state.agent
    if agent is None:
        raise HTTPException(503, "Agent not configured: set TOMATO_AGENT_API_KEY")
    return await agent.chat(body.message, body.tenant_id, may_refund=session.can(ADMIN, body.tenant_id))
