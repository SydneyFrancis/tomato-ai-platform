"""Create the demo account: python -m app.create_demo [--view-all]

A member of one team with a small budget, so visitors can create API keys
without reaching other teams. --view-all also lets it see (not change) every
team and the shared pages. Run it again to get a new password.
"""

import asyncio
import secrets
import sys

import redis.asyncio as aioredis

from .config import MICRO_INR, Settings
from .database import create_engine, create_session_factory
from .passwords import hash_password
from .pg_store import Store
from .pg_user_store import UserStore
from .roles import ACTIVE
from .tables import PLATFORM

DEMO_EMAIL = "demo@tomato.example"
DEMO_NAME = "demo"
DEMO_TOK_LIMIT = 1_000_000
DEMO_INR_LIMIT_MICRO = 100 * MICRO_INR
VIEW_ALL_FLAG = "--view-all"


async def create_demo(store: Store, users: UserStore, view_all: bool) -> str:
    """Return the new password."""
    user = await users.get_by_email(DEMO_EMAIL) or await users.create(DEMO_EMAIL)
    existing = await store.get_meta("demo_tenant")
    tenant_id = int(existing) if existing else 0
    if not tenant_id:
        team = await store.create_team(DEMO_NAME)
        tenant_id = team["tenant_id"]
        await store.set_meta("demo_tenant", str(tenant_id))
    await store.update_team(tenant_id, tok_limit=DEMO_TOK_LIMIT, inr_limit_micro=DEMO_INR_LIMIT_MICRO)
    await users.set_access(user.user_id, is_admin=False, status=ACTIVE)
    await users.replace_roles(user.user_id, {tenant_id: "member", **({PLATFORM: "viewer"} if view_all else {})})
    password = secrets.token_urlsafe(15)
    await users.set_password(user.user_id, await hash_password(password), user.token_version)
    await users.audit("server", "user.create_demo", target=user.user_id)
    return password


async def main(view_all: bool) -> None:
    settings = Settings()
    rdb = aioredis.from_url(settings.redis_url, decode_responses=True)
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        password = await create_demo(Store(session_factory, rdb), UserStore(session_factory, rdb), view_all)
    finally:
        await engine.dispose()
        await rdb.aclose()
    print(f"Demo account:\n  email:    {DEMO_EMAIL}\n  password: {password}")


if __name__ == "__main__":
    if sys.argv[1:] not in ([], [VIEW_ALL_FLAG]):
        sys.exit(f"Usage: python -m app.create_demo [{VIEW_ALL_FLAG}]")
    asyncio.run(main(view_all=VIEW_ALL_FLAG in sys.argv))
