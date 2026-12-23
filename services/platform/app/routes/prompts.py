from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_tenant
from ..deps import get_store
from ..pg_store import Store
from ..roles import READ, WRITE, Session

router = APIRouter(prefix="/api/prompts", tags=["prompts"])


class CreatePrompt(BaseModel):
    prompt_id: str
    name: str
    template: str


class UpdatePrompt(BaseModel):
    template: str


class PromotePrompt(BaseModel):
    version: int


class RenderPrompt(BaseModel):
    variables: dict = {}
    version: int | None = None


@router.post("")
async def create_prompt(body: CreatePrompt, session: Session = Depends(require_tenant(WRITE)), store: Store = Depends(get_store)):
    return await store.create_prompt(session.tenant_id, body.prompt_id, body.name, body.template)


@router.get("")
async def list_prompts(session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    return await store.list_prompts(session.tenant_id)


@router.get("/{prompt_id}")
async def get_prompt(prompt_id: str, session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    p = await store.get_prompt(session.tenant_id, prompt_id)
    if not p:
        raise HTTPException(404, "Prompt not found")
    return p


@router.get("/{prompt_id}/versions")
async def list_versions(prompt_id: str, session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    versions = await store.list_prompt_versions(session.tenant_id, prompt_id)
    if not versions:
        raise HTTPException(404, "Prompt not found")
    return versions


@router.get("/{prompt_id}/versions/{version}")
async def get_version(prompt_id: str, version: int, session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    v = await store.get_prompt_version(session.tenant_id, prompt_id, version)
    if not v:
        raise HTTPException(404, "Version not found")
    return v


@router.put("/{prompt_id}")
async def update_prompt(prompt_id: str, body: UpdatePrompt, session: Session = Depends(require_tenant(WRITE)), store: Store = Depends(get_store)):
    result = await store.update_prompt(session.tenant_id, prompt_id, body.template)
    if not result:
        raise HTTPException(404, "Prompt not found")
    return result


@router.post("/{prompt_id}/promote")
async def promote_prompt(prompt_id: str, body: PromotePrompt, session: Session = Depends(require_tenant(WRITE)), store: Store = Depends(get_store)):
    result = await store.promote_prompt(session.tenant_id, prompt_id, body.version)
    if not result:
        raise HTTPException(404, "Prompt or version not found")
    return result


@router.post("/{prompt_id}/render")
async def render_prompt(prompt_id: str, body: RenderPrompt, session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    rendered = await store.render_prompt(session.tenant_id, prompt_id, body.variables, body.version)
    if rendered is None:
        raise HTTPException(404, "Prompt or version not found")
    return {"prompt_id": prompt_id, "rendered": rendered}
