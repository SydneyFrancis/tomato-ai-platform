from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import require_admin

router = APIRouter(prefix="/api/prompts", tags=["prompts"])


class CreatePrompt(BaseModel):
    prompt_id: str
    name: str
    template: str


class UpdatePrompt(BaseModel):
    template: str


@router.post("")
async def create_prompt(body: CreatePrompt, _=Depends(require_admin)):
    from ..main import store
    return await store.create_prompt(body.prompt_id, body.name, body.template)


@router.get("")
async def list_prompts(_=Depends(require_admin)):
    from ..main import store
    return await store.list_prompts()


@router.get("/{prompt_id}")
async def get_prompt(prompt_id: str, _=Depends(require_admin)):
    from ..main import store
    p = await store.get_prompt(prompt_id)
    if not p:
        raise HTTPException(404, "Prompt not found")
    return p


@router.put("/{prompt_id}")
async def update_prompt(prompt_id: str, body: UpdatePrompt, _=Depends(require_admin)):
    from ..main import store
    result = await store.update_prompt(prompt_id, body.template)
    if not result:
        raise HTTPException(404, "Prompt not found")
    return result
