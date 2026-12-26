from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_tenant
from ..deps import get_prompts, or_404
from ..roles import READ, WRITE, Session
from ..stores import PromptStore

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
async def create_prompt(body: CreatePrompt, session: Session = Depends(require_tenant(WRITE)), prompts: PromptStore = Depends(get_prompts)):
    return await prompts.create_prompt(session.tenant_id, body.prompt_id, body.name, body.template)


@router.get("")
async def list_prompts(session: Session = Depends(require_tenant(READ)), prompts: PromptStore = Depends(get_prompts)):
    return await prompts.list_prompts(session.tenant_id)


@router.get("/{prompt_id}")
async def get_prompt(prompt_id: str, session: Session = Depends(require_tenant(READ)), prompts: PromptStore = Depends(get_prompts)):
    return or_404(await prompts.get_prompt(session.tenant_id, prompt_id), "Prompt not found")


@router.get("/{prompt_id}/versions")
async def list_versions(prompt_id: str, session: Session = Depends(require_tenant(READ)), prompts: PromptStore = Depends(get_prompts)):
    return or_404(await prompts.list_prompt_versions(session.tenant_id, prompt_id), "Prompt not found")


@router.get("/{prompt_id}/versions/{version}")
async def get_version(prompt_id: str, version: int, session: Session = Depends(require_tenant(READ)), prompts: PromptStore = Depends(get_prompts)):
    return or_404(await prompts.get_prompt_version(session.tenant_id, prompt_id, version), "Version not found")


@router.put("/{prompt_id}")
async def update_prompt(prompt_id: str, body: UpdatePrompt, session: Session = Depends(require_tenant(WRITE)), prompts: PromptStore = Depends(get_prompts)):
    return or_404(await prompts.update_prompt(session.tenant_id, prompt_id, body.template), "Prompt not found")


@router.post("/{prompt_id}/promote")
async def promote_prompt(prompt_id: str, body: PromotePrompt, session: Session = Depends(require_tenant(WRITE)), prompts: PromptStore = Depends(get_prompts)):
    return or_404(await prompts.promote_prompt(session.tenant_id, prompt_id, body.version), "Prompt or version not found")


@router.post("/{prompt_id}/render")
async def render_prompt(prompt_id: str, body: RenderPrompt, session: Session = Depends(require_tenant(READ)), prompts: PromptStore = Depends(get_prompts)):
    rendered = await prompts.render_prompt(session.tenant_id, prompt_id, body.variables, body.version)
    if rendered is None:
        raise HTTPException(404, "Prompt or version not found")
    return {"prompt_id": prompt_id, "rendered": rendered}
