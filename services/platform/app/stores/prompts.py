"""Prompt registry: every change is a new version, and one version is live."""

from __future__ import annotations

from sqlalchemy import ColumnElement, Select, func, select, text, update
from sqlalchemy.orm import aliased

from ..models import Prompt, PromptVersion
from .base import SqlStore, seconds


def _is_prompt(tenant_id: int, prompt_id: str) -> ColumnElement[bool]:
    return (Prompt.tenant_id == tenant_id) & (Prompt.prompt_id == prompt_id)


def _is_version(tenant_id: int, prompt_id: str, version: int | None = None) -> ColumnElement[bool]:
    """One version of a prompt, or all of them."""
    of_prompt = (PromptVersion.tenant_id == tenant_id) & (PromptVersion.prompt_id == prompt_id)
    return of_prompt if version is None else of_prompt & (PromptVersion.version == version)


def _select_prompts(tenant_id: int) -> Select:
    """Each prompt with its live version and the number of its newest one."""
    any_version = aliased(PromptVersion)
    latest = select(func.max(any_version.version)).where(
        any_version.tenant_id == Prompt.tenant_id, any_version.prompt_id == Prompt.prompt_id,
    ).scalar_subquery()
    is_live = (
        (PromptVersion.tenant_id == Prompt.tenant_id) & (PromptVersion.prompt_id == Prompt.prompt_id)
        & (PromptVersion.version == Prompt.active_version)
    )
    return select(Prompt, PromptVersion, latest).join(PromptVersion, is_live).where(Prompt.tenant_id == tenant_id)


def _prompt_dict(prompt: Prompt, live: PromptVersion, latest_version: int) -> dict:
    return {
        "prompt_id": prompt.prompt_id, "name": prompt.name, "template": live.template,
        "active_version": prompt.active_version, "latest_version": latest_version, "version": prompt.active_version,
        "created_at": seconds(prompt.created_at), "updated_at": seconds(live.created_at),
    }


class PromptStore(SqlStore):
    async def create_prompt(self, tenant_id: int, prompt_id: str, name: str, template: str) -> dict:
        async with self.Session(tenant_id) as session, session.begin():
            await session.execute(text("SET CONSTRAINTS active_version_exists DEFERRED"))
            session.add(Prompt(tenant_id=tenant_id, prompt_id=prompt_id, name=name, active_version=1))
            session.add(PromptVersion(tenant_id=tenant_id, prompt_id=prompt_id, version=1, template=template))
        return {"prompt_id": prompt_id, "name": name, "version": 1,
                "active_version": 1, "latest_version": 1}

    async def get_prompt(self, tenant_id: int, prompt_id: str) -> dict | None:
        async with self.Session(tenant_id) as session:
            row = (await session.execute(
                _select_prompts(tenant_id).where(Prompt.prompt_id == prompt_id),
            )).one_or_none()
        return _prompt_dict(*row) if row else None

    async def list_prompts(self, tenant_id: int) -> list[dict]:
        async with self.Session(tenant_id) as session:
            rows = (await session.execute(_select_prompts(tenant_id).order_by(Prompt.prompt_id))).all()
        return [_prompt_dict(*row) for row in rows]

    async def get_prompt_version(self, tenant_id: int, prompt_id: str, version: int) -> dict | None:
        async with self.Session(tenant_id) as session:
            pv = (await session.execute(
                select(PromptVersion).where(_is_version(tenant_id, prompt_id, version)),
            )).scalar_one_or_none()
        if not pv:
            return None
        return {"prompt_id": prompt_id, "version": version, "template": pv.template,
                "created_at": seconds(pv.created_at)}

    async def list_prompt_versions(self, tenant_id: int, prompt_id: str) -> list[dict]:
        async with self.Session(tenant_id) as session:
            result = await session.execute(
                select(PromptVersion).where(_is_version(tenant_id, prompt_id)).order_by(PromptVersion.version),
            )
            return [{"version": pv.version, "template": pv.template, "created_at": seconds(pv.created_at)}
                    for pv in result.scalars()]

    async def update_prompt(self, tenant_id: int, prompt_id: str, template: str) -> dict | None:
        """Save the template as a new version and make that version live."""
        async with self.Session(tenant_id) as session, session.begin():
            latest = (await session.execute(
                select(func.max(PromptVersion.version)).where(_is_version(tenant_id, prompt_id)),
            )).scalar_one_or_none()
            if latest is None:
                return None
            session.add(PromptVersion(tenant_id=tenant_id, prompt_id=prompt_id, version=latest + 1, template=template))
            await session.execute(
                update(Prompt).where(_is_prompt(tenant_id, prompt_id)).values(active_version=latest + 1),
            )
        return await self.get_prompt(tenant_id, prompt_id)

    async def promote_prompt(self, tenant_id: int, prompt_id: str, version: int) -> dict | None:
        if not await self.get_prompt_version(tenant_id, prompt_id, version):
            return None
        async with self.Session(tenant_id) as session:
            await session.execute(
                update(Prompt).where(_is_prompt(tenant_id, prompt_id)).values(active_version=version),
            )
            await session.commit()
        return await self.get_prompt(tenant_id, prompt_id)

    async def render_prompt(
        self, tenant_id: int, prompt_id: str, variables: dict, version: int | None = None,
    ) -> str | None:
        """Fill in one version of a prompt, the live one by default."""
        found = await (
            self.get_prompt(tenant_id, prompt_id) if version is None
            else self.get_prompt_version(tenant_id, prompt_id, version)
        )
        if not found:
            return None
        rendered = found["template"]
        for name, val in variables.items():
            rendered = rendered.replace("{{" + name + "}}", str(val))
        return rendered
