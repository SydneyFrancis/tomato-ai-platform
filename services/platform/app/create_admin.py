"""Create an admin, or let one back in: python -m app.create_admin <email> [--root]

Prints a one-time link to set the password. Run it again for the same email if
the link expired or the password is lost.

--root makes this the root account: the server owner, with all access. There is
one, it cannot be transferred, and the portal cannot change it. It can only be
claimed here, so only someone with access to the server can have it.
"""

import asyncio
import re
import sys

import redis.asyncio as aioredis

from .config import Settings
from .database import create_engine, create_session_factory
from .pg_user_store import UserStore
from .roles import ACTIVE
from .routes.users import EMAIL_PATTERN, link_url

ROOT_FLAG = "--root"


async def create_admin(users: UserStore, email: str, root: bool = False) -> str | None:
    """Return a one-time token, or None if someone else is already root."""
    user = await users.get_by_email(email)
    if root and await users.root_id() not in (None, user and user.user_id):
        return None
    user = user or await users.create(email)
    if root or user.is_root:
        token = await users.claim_root(user.user_id)
    else:
        await users.set_access(user.user_id, is_admin=True, status=ACTIVE)
        token = await users.new_link(user.user_id)
    if token:
        await users.audit("server", "user.create_root" if root else "user.create_admin", target=user.user_id)
    return token


async def main(email: str, root: bool) -> None:
    settings = Settings()
    rdb = aioredis.from_url(settings.redis_url, decode_responses=True)
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        token = await create_admin(UserStore(session_factory, rdb), email, root)
    finally:
        await engine.dispose()
        await rdb.aclose()
    if not token:
        sys.exit("There is already a root account, and it cannot be transferred.")
    print(f"Open this link within 72 hours to set the password:\n{link_url(token)}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != ROOT_FLAG]
    if len(args) != 1 or not re.match(EMAIL_PATTERN, args[0]):
        sys.exit(f"Usage: python -m app.create_admin <email> [{ROOT_FLAG}]")
    asyncio.run(main(args[0], root=ROOT_FLAG in sys.argv))
