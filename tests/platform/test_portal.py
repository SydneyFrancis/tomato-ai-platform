"""Sign-in, one-time links, roles and tenant isolation, through the real routes.

They run on a real Postgres with the schema applied and THEY EMPTY ITS TABLES, so they are
skipped unless you name a throwaway one:

    TEST_POSTGRES=localhost:5432 python -m pytest tests/platform
"""

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from functools import partial
from unittest.mock import AsyncMock, patch

import asyncpg
import httpx
import jwt
import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import main
from app.auth import COOKIE_NAME, JWT_AUDIENCE, JWT_ISSUER, SECURE_COOKIE_NAME
from app.create_admin import create_admin
from app.create_demo import DEMO_EMAIL, DEMO_INR_LIMIT_MICRO, create_demo
from app.database import create_engine as real_create_engine, create_session_factory
from app.main import app
from app.redis_keys import PLATFORM, key
from app.stores.keys import hash_key

TEST_POSTGRES = os.getenv("TEST_POSTGRES", "")
PG_DSN = f"postgresql://tomato_platform:localdev@{TEST_POSTGRES}/tomato"
PG_OWNER_DSN = f"postgresql://tomato_owner:localdev@{TEST_POSTGRES}/tomato"
PASSWORD = "correct horse battery"
ADMIN = "root@x.io"
EVAL_RUN = {"prompt_id": "greet", "dataset_id": "d", "versions": [1], "models": ["m"], "api_key": "k"}
# Numbers of the two teams made by the admin fixture, in that order.
SEARCH, ADS = 1, 2

pytestmark = pytest.mark.skipif(not TEST_POSTGRES, reason="TEST_POSTGRES is not set")


@pytest.fixture
def client():
    """Real client with live Postgres for portal integration tests."""
    loop = asyncio.new_event_loop()

    async def cleanup():
        conn = await asyncpg.connect(PG_OWNER_DSN)
        await conn.execute("""
            TRUNCATE usage_events, budgets, audit_events, eval_results, eval_runs, dataset_cases, datasets,
                     prompt_versions, prompts, api_keys, tenant_members, user_links,
                     users, server_meta, model_prices, tenants RESTART IDENTITY CASCADE
        """)
        await conn.execute("INSERT INTO tenants (tenant_id, name) VALUES (0, 'All teams')")
        await conn.close()

    loop.run_until_complete(cleanup())
    loop.close()

    engine = real_create_engine(PG_DSN)
    sf = create_session_factory(engine)
    fake_redis = FakeAsyncRedis(decode_responses=True)

    @asynccontextmanager
    async def _connect(database_url, redis_url):
        yield sf, fake_redis

    with patch("app.main.connect", new=_connect):
        with TestClient(app) as c:
            c.headers["Content-Type"] = "application/json"
            yield c


def run(client, function, *args, **kwargs):
    """Run a coroutine on the app's own event loop."""
    async def call():
        return await function(*args, **kwargs)
    return client.portal.call(call)


def token_of(link):
    assert link.startswith(f"{main.settings.portal_origin}/accept#token=")
    return link.split("#token=")[1]


def accept(c, token, password=PASSWORD):
    return c.post("/api/auth/accept", json={"token": token, "password": password})


def login(c, email, password=PASSWORD, **kwargs):
    return c.post("/api/auth/login", json={"email": email, "password": password}, **kwargs)


@pytest.fixture
def admin(client):
    """Signed in as root, with two teams."""
    assert accept(client, run(client, create_admin, app.state.services.users, ADMIN, root=True)).status_code == 200
    for team in ("search", "ads"):
        assert client.post("/api/teams", json={"name": team}).status_code == 200
    return client


@pytest.fixture
def join(admin):
    """Invite someone, accept their link and return (their client, their id)."""
    def _join(email, **access):
        resp = admin.post("/api/users", json={"email": email, **access})
        assert resp.status_code == 200, resp.text
        c = _as(admin)
        assert accept(c, token_of(resp.json()["link"])).status_code == 200
        return c, resp.json()["user"]["user_id"]
    return _join


def _as(admin, cookies=None):
    """A client with separate cookies on the admin client's event loop."""
    other = TestClient(main.app, cookies=cookies)
    other.headers["Content-Type"] = "application/json"
    other.portal = admin.portal
    return other


# --- signing in ---

def test_login_sets_a_protected_cookie(admin):
    c = _as(admin)
    resp = login(c, " ROOT@x.io ")
    assert resp.status_code == 200
    cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert c.get("/api/auth/me").json()["email"] == ADMIN
    assert "password_hash" not in resp.text


def test_secure_cookie_outside_local_use(admin):
    with patch.object(main.settings, "cookie_secure", True):
        cookie = login(_as(admin), ADMIN).headers["set-cookie"]
    assert cookie.startswith(SECURE_COOKIE_NAME + "=") and "Secure" in cookie and "Path=/" in cookie


def test_wrong_password_and_unknown_email_look_the_same(admin):
    wrong, unknown = login(_as(admin), ADMIN, "not the password"), login(_as(admin), "nobody@x.io")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_login_is_throttled_even_with_the_right_password(admin):
    c = _as(admin)
    for _ in range(5):
        assert login(c, ADMIN, "wrong wrong wrong").status_code == 401
    blocked = login(c, ADMIN)
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 0


def test_successful_logins_do_not_add_up(admin):
    for _ in range(8):
        assert login(_as(admin), ADMIN).status_code == 200


def test_logout_ends_every_session(admin):
    other = _as(admin)
    login(other, ADMIN)
    stolen = other.cookies[COOKIE_NAME]
    assert admin.post("/api/auth/logout").status_code == 200
    assert _as(admin, {COOKIE_NAME: stolen}).get("/api/auth/me").status_code == 401


@pytest.mark.parametrize("change", [
    {"exp": int(time.time()) - 10}, {"aud": "other"}, {"iss": "other"}, {"ver": 999}, {"sub": "usr_missing"},
    {"tenant_id": "1"}, {"tenant_id": -1}, {"tenant_id": True}, {"tenant_id": 1.0}, {"tenant_id": [0]},
])
def test_altered_claims_are_refused(admin, change):
    me = admin.get("/api/auth/me").json()
    good = jwt.decode(admin.cookies[COOKIE_NAME], options={"verify_signature": False})
    assert good["sub"] == me["user_id"] and good["aud"] == JWT_AUDIENCE and good["iss"] == JWT_ISSUER
    forged = jwt.encode({**good, **change}, main.settings.jwt_secret, algorithm="HS256")
    assert _as(admin, {COOKIE_NAME: forged}).get("/api/auth/me").status_code == 401


def test_bad_signature_and_alg_none_are_refused(admin):
    good = jwt.decode(admin.cookies[COOKIE_NAME], options={"verify_signature": False})
    for forged in (jwt.encode(good, "x" * 40, algorithm="HS256"), jwt.encode(good, None, algorithm="none")):
        assert _as(admin, {COOKIE_NAME: forged}).get("/api/auth/me").status_code == 401


def test_other_sites_and_form_posts_are_refused(admin):
    assert login(_as(admin), ADMIN, headers={"Origin": "https://evil.example"}).status_code == 403
    assert login(_as(admin), ADMIN, headers={"Origin": main.settings.portal_origin}).status_code == 200
    form = admin.post("/api/auth/logout", content="a=b", headers={"Content-Type": "text/plain"})
    assert form.status_code == 415


# --- one-time links ---

def test_link_works_once_and_survives_a_refused_password(admin):
    link = admin.post("/api/users", json={"email": "a@x.io"}).json()["link"]
    c = _as(admin)
    assert accept(c, token_of(link), "short").status_code == 400
    assert accept(c, token_of(link), "passwordpassword").status_code == 400
    assert accept(c, token_of(link)).status_code == 200
    assert accept(_as(admin), token_of(link)).status_code == 400


def test_new_link_cancels_the_old_one(admin):
    first = admin.post("/api/users", json={"email": "a@x.io"}).json()
    second = admin.post(f"/api/users/{first['user']['user_id']}/link").json()["link"]
    assert accept(_as(admin), token_of(first["link"])).status_code == 400
    assert accept(_as(admin), token_of(second)).status_code == 200


def test_disabled_user_cannot_return_through_a_link(admin, join):
    member, user_id = join("a@x.io", roles={SEARCH: "member"})
    link = admin.post(f"/api/users/{user_id}/link").json()["link"]
    assert admin.put(f"/api/users/{user_id}", json={"status": "disabled"}).status_code == 200
    assert member.get("/api/auth/me").status_code == 401
    assert accept(_as(admin), token_of(link)).status_code == 400
    assert login(_as(admin), "a@x.io").status_code == 401
    assert admin.post(f"/api/users/{user_id}/link").status_code == 409
    assert admin.put(f"/api/users/{user_id}", json={"status": "active"}).json()["status"] == "active"
    assert login(_as(admin), "a@x.io").status_code == 200


def test_enabling_someone_who_never_set_a_password_keeps_them_invited(admin):
    user_id = admin.post("/api/users", json={"email": "a@x.io"}).json()["user"]["user_id"]
    admin.put(f"/api/users/{user_id}", json={"status": "disabled"})
    assert admin.put(f"/api/users/{user_id}", json={"status": "active"}).json()["status"] == "invited"


def test_duplicate_email_is_refused(admin):
    assert admin.post("/api/users", json={"email": "ROOT@X.io"}).status_code == 409


# --- root and admins ---

def test_root_cannot_be_changed_by_anyone(admin, join):
    root_id = admin.get("/api/auth/me").json()["user_id"]
    other, _ = join("second@x.io", is_admin=True)
    for client in (other, admin):
        for change in ({"status": "disabled"}, {"is_admin": False}, {"roles": {}}):
            assert client.put(f"/api/users/{root_id}", json=change).status_code == 403
        assert client.post(f"/api/users/{root_id}/link").status_code == 403
    me = admin.get("/api/auth/me").json()
    assert me["is_root"] and me["is_admin"] and me["status"] == "active"


def test_root_cannot_be_given_or_taken(admin, join):
    other, other_id = join("second@x.io", is_admin=True)
    assert run(admin, create_admin, app.state.services.users, "second@x.io", root=True) is None
    assert run(admin, create_admin, app.state.services.users, "third@x.io", root=True) is None
    assert "third@x.io" not in admin.get("/api/users").text
    # Extra fields are ignored: nothing in the API can set root.
    admin.put(f"/api/users/{other_id}", json={"is_root": True})
    admin.post("/api/users", json={"email": "fourth@x.io", "is_root": True})
    assert [u["email"] for u in admin.get("/api/users").json() if u["is_root"]] == [ADMIN]


def test_root_can_demote_an_admin(admin, join):
    other, other_id = join("second@x.io", is_admin=True)
    assert other.get("/api/users").status_code == 200
    assert admin.put(f"/api/users/{other_id}", json={"is_admin": False}).status_code == 200
    assert other.get("/api/users").status_code == 401  # its platform session is no longer valid


def test_root_gets_back_in_from_the_server(admin):
    token = run(admin, create_admin, app.state.services.users, ADMIN, root=True)
    assert accept(_as(admin), token, "a brand new password").status_code == 200
    assert admin.get("/api/auth/me").status_code == 401  # the old session ended
    assert login(_as(admin), ADMIN, "a brand new password").json()["is_root"]


def test_claiming_root_locks_out_whoever_had_the_account(client):
    """Someone may already know the password of the account that becomes root, or have it open."""
    first = run(client, create_admin, app.state.services.users, "boss@x.io")
    early = _as(client)
    assert accept(early, first, "known to someone else").status_code == 200
    token = run(client, create_admin, app.state.services.users, "boss@x.io", root=True)
    assert early.get("/api/auth/me").status_code == 401
    assert login(_as(client), "boss@x.io", "known to someone else").status_code == 401
    assert accept(_as(client), token).json()["is_root"]


def test_nobody_can_slip_a_password_in_while_root_is_claimed(client):
    """An admin knows a link for the account, uses it, and root is claimed before the password is saved."""
    async def go():
        users = app.state.services.users
        boss = await users.create("boss@x.io")
        used = await users.use_link(await users.new_link(boss.user_id))
        unused = await users.new_link(boss.user_id)
        token = await create_admin(users, "boss@x.io", root=True)
        assert not await users.set_password(boss.user_id, "attacker", used[1])
        assert await users.use_link(unused) is None
        # Checks that passed just before the claim do not help either.
        assert await users.new_link(boss.user_id) is None
        assert not await users.set_access(boss.user_id, status="disabled")
        root = await users.get(boss.user_id)
        assert root.is_root and root.status == "invited" and root.password_hash == ""
        assert (await users.use_link(token))[0] == boss.user_id
    run(client, go)


def test_root_needs_no_flag_to_get_a_new_link(admin):
    token = run(admin, create_admin, app.state.services.users, ADMIN)
    assert login(_as(admin), ADMIN).status_code == 200  # the old password works until the link is used
    assert accept(_as(admin), token, "a brand new password").json()["is_root"]


# --- roles and tenants ---

ACTIONS = {
    "read": lambda c, t, k: c.get(f"/api/teams/{t}"),
    "traces": lambda c, t, k: c.get(f"/api/dashboard/traces?tenant_id={t}"),
    "issue": lambda c, t, k: c.post(f"/api/teams/{t}/keys", json={"rpm": 60}),
    "route": lambda c, t, k: c.put(f"/api/teams/{t}", json={"routing_policy": "cheapest"}),
    "revoke": lambda c, t, k: c.delete(f"/api/teams/{t}/keys/{k}"),
    "disable": lambda c, t, k: c.put(f"/api/teams/{t}", json={"status": "disabled"}),
    "share": lambda c, t, k: c.put(f"/api/teams/{t}/members", json={"email": ADMIN, "role": "viewer"}),
    "budget": lambda c, t, k: c.put(f"/api/teams/{t}", json={"tok_limit": 0}),
    "inr_budget": lambda c, t, k: c.put(f"/api/teams/{t}", json={"inr_limit_micro": 0}),
    "refund": lambda c, t, k: c.post(f"/api/refunds/{t}", json={"tokens": 5}),
    "reset": lambda c, t, k: c.post(f"/api/teams/{t}/budget/reset"),
}


@pytest.mark.parametrize("role,allowed", [
    ("viewer", {"read", "traces"}),
    ("member", {"read", "traces", "issue", "route"}),
    ("owner", {"read", "traces", "issue", "route", "revoke", "disable", "share"}),
])
def test_what_each_role_can_do(admin, join, role, allowed):
    user, _ = join("a@x.io", roles={SEARCH: role})
    keys = {t: admin.post(f"/api/teams/{t}/keys", json={}).json()["key_id"] for t in (SEARCH, ADS)}
    for name, act in ACTIONS.items():
        assert act(user, SEARCH, keys[SEARCH]).status_code == (200 if name in allowed else 403), name
        assert act(user, ADS, keys[ADS]).status_code == 404, f"{name} on another team"
    assert [t["tenant_id"] for t in user.get("/api/teams").json()] == [SEARCH]
    assert user.get("/api/dashboard/stats").json()["total_teams"] == 1
    assert user.get("/api/users").status_code == 403
    assert user.get("/api/audit").status_code == (200 if role == "owner" else 403)


def test_key_can_only_be_revoked_through_its_own_team(admin, join):
    owner, _ = join("a@x.io", roles={SEARCH: "owner"})
    ads_key = admin.post(f"/api/teams/{ADS}/keys", json={}).json()["key_id"]
    assert owner.delete(f"/api/teams/{SEARCH}/keys/{ads_key}").status_code == 404
    assert admin.get(f"/api/teams/{ADS}/keys").json()[0]["status"] == "active"


def test_role_change_applies_to_an_open_session(admin, join):
    user, user_id = join("a@x.io", roles={SEARCH: "member"})
    assert ACTIONS["issue"](user, SEARCH, "").status_code == 200
    admin.put(f"/api/users/{user_id}", json={"roles": {SEARCH: "viewer"}})
    assert ACTIONS["issue"](user, SEARCH, "").status_code == 403
    admin.put(f"/api/users/{user_id}", json={"roles": {}})
    assert user.get("/api/auth/me").status_code == 401


def test_owner_manages_members_but_not_accounts(admin, join):
    owner, _ = join("own@x.io", roles={SEARCH: "owner"})
    other, other_id = join("b@x.io", roles={ADS: "viewer"})
    assert owner.put(f"/api/teams/{SEARCH}/members", json={"email": "b@x.io", "role": "member"}).status_code == 200
    assert other.get("/api/auth/me").json()["roles"] == {str(ADS): "viewer", str(SEARCH): "member"}
    assert owner.put(f"/api/teams/{SEARCH}/members", json={"email": "new@x.io", "role": "viewer"}).status_code == 404
    assert owner.put(f"/api/teams/{SEARCH}/members", json={"email": "b@x.io", "role": "admin"}).status_code == 400
    assert owner.post("/api/users", json={"email": "new@x.io"}).status_code == 403
    assert owner.post(f"/api/users/{other_id}/link").status_code == 403
    assert owner.delete(f"/api/teams/{SEARCH}/members/{other_id}").status_code == 200
    assert other.get("/api/auth/me").json()["roles"] == {str(ADS): "viewer"}


def test_all_teams_role_covers_new_teams_but_is_not_admin(admin, join):
    user, user_id = join("a@x.io", roles={PLATFORM: "owner"})
    viewer, viewer_id = join("v@x.io", roles={PLATFORM: "viewer"})
    later = admin.post("/api/teams", json={"name": "later"}).json()["tenant_id"]
    assert user.get(f"/api/teams/{later}").status_code == 200
    assert user.get("/api/dashboard/stats").status_code == 200
    assert user.put(f"/api/teams/{later}", json={"tok_limit": 5}).status_code == 403
    assert user.delete(f"/api/teams/{PLATFORM}/members/{viewer_id}").status_code == 422
    assert user.put(f"/api/teams/{PLATFORM}/members", json={"email": "v@x.io", "role": "owner"}).status_code == 422
    assert viewer.get("/api/prompts").status_code == 200
    assert viewer.post("/api/prompts", json={"prompt_id": "p", "name": "n", "template": "t"}).status_code == 403


def test_teams_are_numbered_and_names_are_only_labels(admin):
    first = admin.post("/api/teams", json={}).json()
    again = admin.post("/api/teams", json={"name": "search"}).json()  # the same name is fine
    assert (first["tenant_id"], first["name"]) == (3, "") and (again["tenant_id"], again["name"]) == (4, "search")
    key = admin.post("/api/teams/4/keys", json={}).json()
    assert key["api_key"].startswith("sk-4-") and key["tenant_id"] == 4
    assert run(admin, app.state.services.teams.r.hgetall, "tenants") == {"1": "search", "2": "ads", "3": "", "4": "search"}

    async def values():
        r = app.state.services.teams.r
        return [v for k in await r.keys("*") if k != "tenants" and await r.type(k) == "hash" for v in (await r.hgetall(k)).values()]
    assert "search" not in run(admin, values)


def test_a_team_must_be_given_as_a_number(admin):
    for bad in ("search", "0", "-1", "1:x", "1.5"):
        for path in ("", "/keys", "/members", "/budget"):
            assert admin.get(f"/api/teams/{bad}{path}").status_code == 422, bad
        assert admin.get(f"/api/refunds/{bad}").status_code == 422
    assert admin.get("/api/dashboard/traces?tenant_id=search").status_code == 422
    assert admin.get("/api/teams/999").status_code == 404


def test_roles_must_name_a_real_team_and_role(admin):
    for roles, status in (({99: "viewer"}, 400), ({SEARCH: "god"}, 400), ({"search": "viewer"}, 422)):
        assert admin.post("/api/users", json={"email": "a@x.io", "roles": roles}).status_code == status


def test_key_rpm_limits(admin, join):
    member, _ = join("a@x.io", roles={SEARCH: "member"})
    for rpm, status in ((0, 400), (601, 400), (600, 200), (-1, 422)):
        assert member.post(f"/api/teams/{SEARCH}/keys", json={"rpm": rpm}).status_code == status, rpm
    assert admin.post(f"/api/teams/{SEARCH}/keys", json={"rpm": 0}).status_code == 200


def test_who_created_a_key_is_recorded(admin, join):
    member, user_id = join("a@x.io", roles={SEARCH: "member"})
    key = member.post(f"/api/teams/{SEARCH}/keys", json={}).json()
    listed = member.get(f"/api/teams/{SEARCH}/keys").json()[0]
    assert listed["created_by"] == "a@x.io" and listed["created_at"] > 0 and "api_key" not in listed
    admin.put(f"/api/users/{user_id}", json={"status": "disabled"})
    assert [k["key_id"] for k in admin.get(f"/api/users/{user_id}/keys").json()] == [key["key_id"]]
    audit = admin.get("/api/audit").json()
    assert any(e["action"] == "key.create" and e["email"] == "a@x.io" and e["target"] == key["key_id"] for e in audit)
    assert key["api_key"] not in str(audit)


def test_demo_account(admin):
    password = run(admin, create_demo, app.state.services, view_all=False)
    demo = _as(admin)
    assert login(demo, DEMO_EMAIL, password).status_code == 200
    demo_team = demo.get("/api/auth/me").json()["tenant_id"]
    assert demo_team == 3
    assert ACTIONS["issue"](demo, demo_team, "").status_code == 200
    assert ACTIONS["read"](demo, SEARCH, "").status_code == 404
    assert demo.get(f"/api/teams/{demo_team}").json()["inr_limit_micro"] == DEMO_INR_LIMIT_MICRO
    assert demo.get("/api/dashboard/stats").json()["total_teams"] == 1
    again = run(admin, create_demo, app.state.services, view_all=True)
    assert login(_as(admin), DEMO_EMAIL, password).status_code == 401
    demo = _as(admin)
    assert login(demo, DEMO_EMAIL, again).status_code == 200
    assert demo.get("/api/dashboard/stats").json()["total_teams"] == 3
    assert ACTIONS["issue"](demo, SEARCH, "").status_code == 403


# --- one session, one tenant ---

@pytest.fixture
def two_tenants(admin, join):
    """Owner of two tenants, with a prompt, dataset, eval run, key, trace and refund in each and in All teams."""
    user, _ = join("a@x.io", roles={ADS: "owner", SEARCH: "owner"})
    for tenant in (PLATFORM, ADS, SEARCH):
        c = user if tenant else admin
        assert c.post("/api/auth/switch", json={"tenant_id": tenant}).status_code == 200
        label = f"tenant {tenant}"
        c.post("/api/prompts", json={"prompt_id": "greet", "name": label, "template": label})
        c.post("/api/datasets", json={"dataset_id": "d", "name": label, "prompt_id": "greet", "cases": [{"input": label}]})
        with patch("app.routes.eval_runs.run_eval") as run_eval:
            started = c.post("/api/eval-runs", json=EVAL_RUN)
        assert started.status_code == 200, started.text
        assert tenant in (*run_eval.call_args.args, *run_eval.call_args.kwargs.values())
        run(admin, app.state.services.evals.append_eval_result, tenant, started.json()["run_id"], {"version": 1, "model": label})
        run(admin, app.state.services.teams.r.xadd, key("trace.events", tenant), {
            "data": json.dumps({"tenant_id": tenant, "status": 200, "latency_ms": 5, "ts": time.time()}),
        })
        run(admin, app.state.services.refund_agent.manual_refund, tenant, 1, label)
        run(admin, app.state.services.users.audit, "server", label, tenant)
        if tenant:
            c.post(f"/api/teams/{tenant}/keys", json={})
    return user


def test_token_carries_the_tenant_and_editing_it_fails(two_tenants, admin):
    token = two_tenants.cookies[COOKIE_NAME]
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["tenant_id"] == SEARCH and type(claims["tenant_id"]) is int
    assert set(claims) == {"iss", "aud", "sub", "tenant_id", "ver", "jti", "iat", "exp"}
    # Even to a tenant this person belongs to, the edited token is refused outright.
    header, _, signature = token.split(".")
    for tenant in (ADS, PLATFORM):
        payload = jwt.encode({**claims, "tenant_id": tenant}, "k" * 40, algorithm="HS256").split(".")[1]
        edited = _as(admin, {COOKIE_NAME: f"{header}.{payload}.{signature}"})
        assert edited.get("/api/auth/me").status_code == 401
        assert edited.get(f"/api/teams/{ADS}").status_code == 401


def test_session_sees_only_its_own_tenant(two_tenants):
    user = two_tenants
    assert user.get("/api/auth/me").json()["tenants"] == [
        {"tenant_id": SEARCH, "name": "search"}, {"tenant_id": ADS, "name": "ads"},
    ]
    for tenant, other in ((SEARCH, ADS), (ADS, SEARCH)):
        label = f"tenant {tenant}"
        assert user.post("/api/auth/switch", json={"tenant_id": tenant}).json()["tenant_id"] == tenant
        assert [t["tenant_id"] for t in user.get("/api/teams").json()] == [tenant]
        assert user.get("/api/prompts/greet").json()["template"] == label
        assert [p["name"] for p in user.get("/api/prompts").json()] == [label]
        assert [v["template"] for v in user.get("/api/prompts/greet/versions").json()] == [label]
        assert user.get("/api/prompts/greet/versions/1").json()["template"] == label
        assert user.post("/api/prompts/greet/render", json={"variables": {}}).json()["rendered"] == label
        assert [d["name"] for d in user.get("/api/datasets").json()] == [label]
        assert user.get("/api/datasets/d").json()["cases"] == [{"input": label}]
        runs = user.get("/api/eval-runs").json()
        assert len(runs) == 1
        assert user.get(f"/api/eval-runs/{runs[0]['run_id']}").json()["results"][0]["model"] == label
        assert user.get(f"/api/eval-runs/{runs[0]['run_id']}/summary").json()["summary"][0]["model"] == label
        assert {e["tenant_id"] for e in user.get("/api/dashboard/traces").json()} == {tenant}
        assert list(user.get("/api/dashboard/analytics").json()["by_team"]) == [str(tenant)]
        assert [e["reason"] for e in user.get("/api/refunds").json()] == [label]
        assert {e["tenant_id"] for e in user.get("/api/audit").json()} == {tenant}
        for path in (f"/api/teams/{other}", f"/api/teams/{other}/keys", f"/api/dashboard/traces?tenant_id={other}",
                     f"/api/refunds/{other}"):
            assert user.get(path).status_code == 404


def test_changes_stay_in_the_session_tenant(two_tenants, admin):
    user = two_tenants  # working in SEARCH
    assert user.put("/api/prompts/greet", json={"template": "changed"}).status_code == 200
    assert user.post("/api/prompts/greet/promote", json={"version": 1}).status_code == 200
    user.post("/api/datasets", json={"dataset_id": "new", "name": "n", "prompt_id": "greet", "cases": [{}]})
    for tenant, versions, active, datasets in ((SEARCH, 2, 1, 2), (ADS, 1, 1, 1), (PLATFORM, 1, 1, 1)):
        assert len(run(admin, app.state.services.prompts.list_prompt_versions, tenant, "greet")) == versions
        assert run(admin, app.state.services.prompts.get_prompt, tenant, "greet")["active_version"] == active
        assert len(run(admin, app.state.services.evals.list_datasets, tenant)) == datasets


def test_prompts_and_datasets_exist_only_in_their_own_tenant(admin, join):
    user, _ = join("a@x.io", roles={SEARCH: "owner"})
    user.post("/api/prompts", json={"prompt_id": "greet", "name": "n", "template": "mine"})
    user.post("/api/datasets", json={"dataset_id": "d", "name": "n", "prompt_id": "greet", "cases": [{}]})
    with patch("app.routes.eval_runs.run_eval"):
        assert user.post("/api/eval-runs", json=EVAL_RUN).status_code == 200
        assert admin.post("/api/eval-runs", json=EVAL_RUN).status_code == 404
    assert user.post("/api/prompts/greet/promote", json={"version": 1}).status_code == 200
    assert user.put("/api/prompts/greet", json={"template": "second"}).status_code == 200
    for path in ("/api/prompts/greet", "/api/datasets/d"):
        assert admin.get(path).status_code == 404


def test_page_left_open_for_another_tenant_cannot_save(two_tenants):
    prompt = {"prompt_id": "p", "name": "n", "template": "t"}
    stale = two_tenants.post("/api/prompts", json=prompt, headers={"X-Tenant-Id": str(ADS)})  # session is SEARCH
    assert stale.status_code == 412
    assert two_tenants.get("/api/prompts/p").status_code == 404
    assert two_tenants.get("/api/auth/me", headers={"X-Tenant-Id": str(ADS)}).status_code == 200
    assert two_tenants.post("/api/prompts", json=prompt, headers={"X-Tenant-Id": str(SEARCH)}).status_code == 200


def test_switching_needs_membership_and_does_not_extend_the_session(two_tenants, admin, join):
    before = jwt.decode(two_tenants.cookies[COOKIE_NAME], options={"verify_signature": False})["exp"]
    for tenant, status in ((PLATFORM, 404), (99, 404), (-1, 404), ("ads", 422), (None, 422)):
        assert two_tenants.post("/api/auth/switch", json={"tenant_id": tenant}).status_code == status
    two_tenants.post("/api/auth/switch", json={"tenant_id": ADS})
    assert jwt.decode(two_tenants.cookies[COOKIE_NAME], options={"verify_signature": False})["exp"] == before
    outsider, _ = join("b@x.io", roles={ADS: "owner"})
    assert outsider.post("/api/auth/switch", json={"tenant_id": SEARCH}).status_code == 404


def test_admin_working_in_one_tenant_is_limited_to_it(admin):
    assert admin.get("/api/auth/me").json()["tenant_id"] == PLATFORM
    assert admin.post("/api/auth/switch", json={"tenant_id": ADS}).status_code == 200
    assert admin.get(f"/api/teams/{SEARCH}").status_code == 404
    assert admin.get("/api/users").status_code == 403
    assert admin.put(f"/api/teams/{ADS}", json={"tok_limit": 5}).status_code == 200
    assert admin.post("/api/auth/switch", json={"tenant_id": PLATFORM}).status_code == 200
    assert admin.get("/api/users").status_code == 200


def test_user_without_a_team_can_sign_in_but_sees_nothing(admin, join):
    user, user_id = join("a@x.io")
    me = user.get("/api/auth/me").json()
    assert me["tenant_id"] is None and me["tenants"] == []
    assert user.get("/api/teams").json() == []
    for path in ("/api/prompts", "/api/dashboard/stats", "/api/pricing", "/api/audit"):
        assert user.get(path).status_code == 403
    admin.put(f"/api/users/{user_id}", json={"roles": {ADS: "viewer"}})
    assert user.post("/api/auth/switch", json={"tenant_id": ADS}).status_code == 200
    assert user.get("/api/dashboard/stats").status_code == 200


def test_every_tenant_table_is_named_after_its_tenant(two_tenants, admin):
    not_tenant_owned = ("tenants", "apikey:", "price:", "login_fail", "budget.alerts", "budget.anomalies", "usage.events")
    keys = [k for k in run(admin, app.state.services.teams.r.keys, "*") if not k.startswith(not_tenant_owned)]
    assert keys and all(k.split(":")[1] in (str(ADS), str(SEARCH), str(PLATFORM)) for k in keys), keys


def test_login_limit_per_address(admin):
    with patch("app.stores.users.MAX_FAILURES_PER_IP", 3):
        run(admin, app.state.services.teams.r.delete, "login_fail_ip:testclient")
        statuses = [login(_as(admin), f"u{i}@x.io").status_code for i in range(4)]
    assert statuses == [401, 401, 401, 429]


# --- money ---

def ledger(admin, tenant):
    async def read():
        async with app.state.services.teams.Session(PLATFORM) as session:
            events = await session.execute(text(
                "SELECT kind, tokens, cost_micro, reason FROM usage_events WHERE tenant_id = :t ORDER BY created_at"), {"t": tenant})
            total = await session.execute(text("SELECT tok_used, inr_used_micro FROM budgets WHERE tenant_id = :t"), {"t": tenant})
            return [tuple(e) for e in events], tuple(total.one())
    return run(admin, read)


def test_charges_refunds_and_resets_are_in_the_ledger(admin):
    services = app.state.services
    key_id = admin.post(f"/api/teams/{SEARCH}/keys", json={}).json()["key_id"]
    charge = {"tenant_id": SEARCH, "request_id": "req_1", "key_id": key_id, "model": "m", "tokens": 100, "cost_micro": 40}
    for _ in range(2):  # delivered twice, counted once
        run(admin, services.teams.r.xadd, "usage.events", charge)
    for _ in range(50):
        if run(admin, services.teams.r.xinfo_groups, "usage.events")[0]["entries-read"] == 2:
            break
        time.sleep(0.1)
    time.sleep(0.2)
    assert ledger(admin, SEARCH) == ([("charge", 100, 40, "")], (100, 40))
    assert admin.post(f"/api/refunds/{SEARCH}", json={"tokens": 30, "reason": "slow"}).status_code == 200
    assert admin.post(f"/api/refunds/{SEARCH}", json={"tokens": -30}).status_code == 422
    assert ledger(admin, SEARCH)[1] == (70, 40)

    run(admin, services.teams.r.delete, f"bud:{SEARCH}")  # Redis lost its data
    run(admin, services.sync_to_redis)
    assert admin.get(f"/api/teams/{SEARCH}/budget").json()["tok_used"] == 70

    assert admin.post(f"/api/teams/{SEARCH}/budget/reset").status_code == 200
    events, total = ledger(admin, SEARCH)
    assert [e[0] for e in events] == ["charge", "refund", "reset"] and total == (0, 0)


# --- prompts, evals, experiments, agent ---

def test_prompt_versions(admin):
    admin.post("/api/auth/switch", json={"tenant_id": SEARCH})
    admin.post("/api/prompts", json={"prompt_id": "greet", "name": "Greeting", "template": "Hi {{name}}"})
    changed = admin.put("/api/prompts/greet", json={"template": "Hello {{name}}"}).json()
    assert (changed["active_version"], changed["template"]) == (2, "Hello {{name}}")
    promoted = admin.post("/api/prompts/greet/promote", json={"version": 1}).json()
    assert (promoted["active_version"], promoted["latest_version"], promoted["template"]) == (1, 2, "Hi {{name}}")
    assert [p["latest_version"] for p in admin.get("/api/prompts").json()] == [2]
    assert [v["version"] for v in admin.get("/api/prompts/greet/versions").json()] == [1, 2]
    for version, text_ in ((None, "Hi Asha"), (2, "Hello Asha")):
        body = {"variables": {"name": "Asha"}, "version": version}
        assert admin.post("/api/prompts/greet/render", json=body).json()["rendered"] == text_
    assert admin.post("/api/prompts/greet/promote", json={"version": 9}).status_code == 404
    assert admin.put("/api/prompts/none", json={"template": "x"}).status_code == 404


def test_eval_run_compares_versions(admin):
    admin.post("/api/auth/switch", json={"tenant_id": SEARCH})
    admin.post("/api/prompts", json={"prompt_id": "greet", "name": "n", "template": "Capital of {{c}}?"})
    run(admin, app.state.services.prices.set_pricing, "__default__", 1000, 2000)
    admin.put("/api/prompts/greet", json={"template": "Tell me: capital of {{c}}?"})
    admin.post("/api/datasets", json={"dataset_id": "d", "name": "n", "prompt_id": "greet", "cases": [
        {"variables": {"c": "France"}, "expected": "Paris"}, {"variables": {"c": "Spain"}, "expected": "Madrid"}]})

    def gateway(request):
        body = json.loads(request.content)
        assert request.headers["Authorization"] == "Bearer k"
        assert request.headers["X-Tomato-Cache"] == "off"
        prompt = body["messages"][-1]["content"]
        if prompt.endswith("Score:"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "0.5"}}]})
        if body["model"] == "broken":
            return httpx.Response(502)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "Paris" if "France" in prompt else "Rome"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        })

    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(gateway))
    with patch("app.eval_runner.httpx.AsyncClient", client):
        for judge in (None, "judge"):
            started = admin.post("/api/eval-runs", json={**EVAL_RUN, "versions": [1, 2, 7], "models": ["m", "broken"], "judge_model": judge})
            run_id = started.json()["run_id"]
            for _ in range(100):
                found = admin.get(f"/api/eval-runs/{run_id}").json()
                if found["status"] != "running":
                    break
                time.sleep(0.05)
            assert (found["status"], found["error"]) == ("completed", "")
            assert len(found["results"]) == 10  # 2 cases x (2 versions x 2 models + 1 missing version)
            assert sum("error" in r for r in found["results"]) == 6
            rows = admin.get(f"/api/eval-runs/{run_id}/summary").json()["summary"]
            assert [(r["version"], r["model"], r["cases"], r["total_tokens"]) for r in rows] == [(1, "m", 2, 24), (2, "m", 2, 24)]
            assert rows[0]["avg_accuracy"] == 0.5
            assert rows[0]["cost_micro"] == 2 * 14  # per case: 10 tokens in at 1000 and 2 out at 2000 per 1000 tokens
            assert (rows[0]["avg_judge_score"] is None) == (judge is None)
    assert [r["run_id"] for r in admin.get("/api/eval-runs").json()][0] == run_id


def test_a_failed_eval_run_says_why(admin):
    admin.post("/api/auth/switch", json={"tenant_id": SEARCH})
    admin.post("/api/prompts", json={"prompt_id": "greet", "name": "n", "template": "t"})
    admin.post("/api/datasets", json={"dataset_id": "d", "name": "n", "prompt_id": "greet", "cases": [{"a": 1}]})
    with patch.object(type(app.state.services.prompts), "render_prompt", side_effect=RuntimeError("boom")):
        run_id = admin.post("/api/eval-runs", json=EVAL_RUN).json()["run_id"]
        time.sleep(0.3)
    found = admin.get(f"/api/eval-runs/{run_id}").json()
    assert (found["status"], found["error"]) == ("failed", "RuntimeError: boom")


def test_experiments(admin):
    url = f"/api/teams/{SEARCH}/experiments"
    made = admin.post(url, json={"name": "cheap?", "traffic_pct": 20, "variant_b": {"model": "x"}}).json()
    assert (made["status"], made["traffic_pct"], made["variant_b"]) == ("active", 20, {"model": "x"})
    one = f"{url}/{made['experiment_id']}"
    assert admin.patch(one, json={"status": "paused"}).json()["status"] == "paused"
    assert admin.patch(one, json={}).status_code == 400
    assert [e["experiment_id"] for e in admin.get(url).json()] == [made["experiment_id"]]
    assert admin.get(f"{one}/metrics").json()["metrics"] == {}
    assert admin.get(f"{url}/none").status_code == 404


def test_agent_works_for_the_callers_team_only(admin, join):
    member, _ = join("m@x.io", roles={SEARCH: "member"})
    app.state.agent = agent = AsyncMock()
    agent.chat.return_value = {"response": "done"}

    def ask(c, tenant):
        return c.post("/api/agent/chat", json={"message": "refund me", "tenant_id": tenant}).status_code

    assert (ask(member, SEARCH), ask(member, ADS), ask(_as(admin), SEARCH)) == (200, 404, 401)
    assert agent.chat.call_args.kwargs == {"may_refund": False}
    assert ask(admin, SEARCH) == 200 and agent.chat.call_args.kwargs == {"may_refund": True}
    assert ask(admin, 99) == 404
    app.state.agent = None
    assert ask(admin, SEARCH) == 503


def test_prices_reach_the_gateway(admin):
    for price in (5, 7):
        assert admin.put("/api/pricing/m", json={"in_micro_per_1k": price, "out_micro_per_1k": 9}).status_code == 200
    assert admin.get("/api/pricing").json() == [{"model": "m", "in_micro_per_1k": 7, "out_micro_per_1k": 9}]
    stored = run(admin, app.state.services.teams.r.hgetall, "price:m")
    assert stored == {"in_micro_per_1k": "7", "out_micro_per_1k": "9"}


def test_a_session_covers_one_tenant(admin):
    """Row-level security is the safety net for a query that forgets to filter by tenant."""
    for tenant in (SEARCH, ADS):
        admin.post(f"/api/teams/{tenant}/keys", json={"rpm": 1})

    async def tenants_seen(tenant):
        async with app.state.services.teams.Session(tenant) as session:
            seen = []
            for _ in range(2):  # the second time in a new transaction
                seen.append(set((await session.execute(text("SELECT tenant_id FROM api_keys"))).scalars()))
                await session.commit()
        return seen

    for tenant, visible in ((SEARCH, {SEARCH}), (ADS, {ADS}), (PLATFORM, {SEARCH, ADS})):
        assert run(admin, tenants_seen, tenant) == [visible, visible]


def test_playground_is_limited_and_charged_as_the_team(two_tenants):
    seen = []

    def gateway(request):
        seen.append(request)
        return reply

    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(gateway))
    with patch("app.routes.playground.httpx.AsyncClient", client):
        def ask():
            return two_tenants.post("/api/playground/completions", json={"messages": [{"role": "user", "content": "hi"}]})

        reply = httpx.Response(200, json={"choices": []})
        assert ask().json() == {"choices": []} and ask().status_code == 200
        assert json.loads(seen[0].content)["model"] == "auto"
        [team] = [t["tenant_id"] for t in two_tenants.get("/api/teams").json()]
        api_key = seen[0].headers["Authorization"].removeprefix("Bearer ")
        assert api_key.startswith(f"sk-{team}-") and seen[1].headers["Authorization"] == seen[0].headers["Authorization"]
        cached = run(two_tenants, app.state.services.keys.r.hgetall, f"apikey:{hash_key(api_key)}")
        assert (cached["tenant_id"], cached["status"]) == (str(team), "active")
        assert [k["key_id"] for k in two_tenants.get(f"/api/teams/{team}/keys").json()].count("playground") == 1
        for refusal in (httpx.Response(429, json={"error": {"message": "slow down"}}), httpx.Response(429, text="slow down")):
            reply = refusal
            resp = ask()
            assert (resp.status_code, resp.json()["detail"]) == (429, "slow down")


def test_playground_needs_a_team(admin):
    admin.post("/api/auth/switch", json={"tenant_id": PLATFORM})
    assert admin.post("/api/playground/completions", json={"messages": []}).status_code == 400


@pytest.mark.parametrize("portal,origin,status", [
    ("http://p.io", "http://p.io", 401), ("http://p.io", "https://p.io", 401), ("https://p.io", "https://p.io", 401),
    ("https://p.io", "http://p.io", 403), ("http://p.io", "https://p.io.evil.io", 403), ("http://p.io", "null", 403),
])
def test_which_origin_may_sign_in(client, portal, origin, status):
    with patch("app.main.settings.portal_origin", portal):
        assert login(client, "nobody@x.io", headers={"Origin": origin}).status_code == status
