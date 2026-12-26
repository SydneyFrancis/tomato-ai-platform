"""Create the demo account: python -m app.create_demo [--view-all]

A member of one team with a small budget, so visitors can create API keys
without reaching other teams. --view-all also lets it see (not change) every
team and the shared pages. Run it again to get a new password.
"""

import asyncio
import secrets
import sys

from .config import MICRO_INR, Settings
from .database import connect
from .passwords import hash_password
from .deps import Services
from .roles import ACTIVE
from .redis_keys import PLATFORM

DEMO_EMAIL = "demo@tomato.example"
DEMO_NAME = "demo"
DEMO_TOK_LIMIT = 1_000_000
DEMO_INR_LIMIT_MICRO = 100 * MICRO_INR
VIEW_ALL_FLAG = "--view-all"


async def create_demo(services: Services, view_all: bool) -> str:
    """Return the new password."""
    teams, users, meta = services.teams, services.users, services.meta
    user = await users.get_by_email(DEMO_EMAIL) or await users.create(DEMO_EMAIL)
    existing = await meta.get_meta("demo_tenant")
    tenant_id = int(existing) if existing else 0
    if not tenant_id:
        team = await teams.create_team(DEMO_NAME)
        tenant_id = team["tenant_id"]
        await meta.set_meta("demo_tenant", str(tenant_id))
    await teams.update_team(tenant_id, tok_limit=DEMO_TOK_LIMIT, inr_limit_micro=DEMO_INR_LIMIT_MICRO)
    await users.set_access(user.user_id, is_admin=False, status=ACTIVE)
    await users.replace_roles(user.user_id, {tenant_id: "member", **({PLATFORM: "viewer"} if view_all else {})})
    password = secrets.token_urlsafe(15)
    await users.set_password(user.user_id, await hash_password(password), user.token_version)
    await users.audit("server", "user.create_demo", target=user.user_id)
    return password


async def main(view_all: bool) -> None:
    settings = Settings()
    async with connect(settings.database_url, settings.redis_url) as (session_factory, rdb):
        password = await create_demo(Services.create(settings, session_factory, rdb), view_all)
    print(f"Demo account:\n  email:    {DEMO_EMAIL}\n  password: {password}")


if __name__ == "__main__":
    if sys.argv[1:] not in ([], [VIEW_ALL_FLAG]):
        sys.exit(f"Usage: python -m app.create_demo [{VIEW_ALL_FLAG}]")
    asyncio.run(main(view_all=VIEW_ALL_FLAG in sys.argv))
