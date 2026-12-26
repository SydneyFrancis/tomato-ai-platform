"""Checks the schema on a real Postgres, connected as the services connect.

    pip install 'psycopg[binary]' pytest
    DATABASE_ADMIN_URL=... PLATFORM_DB_PASSWORD=... AI_DB_PASSWORD=... pytest db/tests

Use an empty, throwaway database: the tests leave data behind.
"""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import errors
from psycopg.conninfo import make_conninfo

ADMIN_URL = os.environ["DATABASE_ADMIN_URL"]
PLATFORM_URL = make_conninfo(ADMIN_URL, user="tomato_platform", password=os.environ["PLATFORM_DB_PASSWORD"])
AI_URL = make_conninfo(ADMIN_URL, user="tomato_ai", password=os.environ["AI_DB_PASSWORD"])
TENANT_TABLES = ("tenants", "tenant_members", "api_keys", "usage_events", "budgets", "prompts", "prompt_versions", "datasets",
                 "dataset_cases", "eval_runs", "eval_results", "request_traces", "audit_events", "ab_experiments", "mock_orders")
VECTOR = "[" + ",".join(["1"] + ["0"] * 255) + "]"


@contextmanager
def session(tenant=None, user=None, url=PLATFORM_URL):
    """One transaction with the claims of a verified JWT."""
    with psycopg.connect(url) as c:
        for name, value in (("tenant_id", tenant), ("user_id", user)):
            if value is not None:
                c.execute("SELECT set_config(%s, %s, true)", (f"app.{name}", str(value)))
        yield c


@pytest.fixture(scope="module")
def two():
    """Two tenants with one row in every table. Returns (a, b, user of a)."""
    ids = []
    with session(0) as c:
        for n in "ab":
            t = c.execute("INSERT INTO tenants (name) VALUES (%s) RETURNING tenant_id", (n,)).fetchone()[0]
            u = c.execute("INSERT INTO users (email) VALUES (%s) RETURNING user_id", (f"{n}{t}@x.io",)).fetchone()[0]
            c.execute("INSERT INTO tenant_members VALUES (%s, %s, 'owner')", (t, u))
            ids.append((t, u))
    for t, u in ids:
        with session(t, u) as c:
            c.execute("INSERT INTO api_keys (tenant_id, key_id, key_hash) VALUES (%s, 'k', %s)", (t, f"hash{t}"))
            c.execute("INSERT INTO usage_events (tenant_id, request_id, kind, key_id, tokens, cost_micro) VALUES (%s, 'r', 'charge', 'k', 10, 5)", (t,))
            c.execute("INSERT INTO prompts (tenant_id, prompt_id, name) VALUES (%s, 'p', 'n')", (t,))
            c.execute("INSERT INTO prompt_versions (tenant_id, prompt_id, version, template) VALUES (%s, 'p', 1, 'hi')", (t,))
            c.execute("INSERT INTO datasets (tenant_id, dataset_id, name, prompt_id) VALUES (%s, 'd', 'n', 'p')", (t,))
            c.execute("INSERT INTO dataset_cases (tenant_id, dataset_id, case_index) VALUES (%s, 'd', 0)", (t,))
            c.execute("INSERT INTO eval_runs (tenant_id, run_id, prompt_id, dataset_id, versions, models) VALUES (%s, 'e', 'p', 'd', '{1}', '{m}')", (t,))
            c.execute("INSERT INTO eval_results (tenant_id, run_id, case_index, version, model) VALUES (%s, 'e', 0, 1, 'm')", (t,))
            c.execute("INSERT INTO request_traces (tenant_id, stream_id, request_id, source, status, latency_ms, created_at) VALUES (%s, '1-0', 'r', 'gateway', 200, 1, now())", (t,))
            c.execute("INSERT INTO audit_events (tenant_id, user_id, action) VALUES (%s, %s, 'x')", (t, u))
            c.execute("INSERT INTO ab_experiments (tenant_id, experiment_id, name) VALUES (%s, 'x', 'n')", (t,))
        with psycopg.connect(ADMIN_URL) as c:  # demo data, which only a migration writes
            c.execute("INSERT INTO mock_orders (tenant_id, order_id, customer, product, amount_inr) VALUES (%s, 'o', 'c', 'p', 1)", (t,))
        with session(t, url=AI_URL) as c:
            c.execute("INSERT INTO cache_entries VALUES (%s, 'ctx', 'h', %s, '{}', now() + interval '1 hour')", (t, VECTOR))
    return ids[0][0], ids[1][0], ids[0][1]


def tenants_seen(c, table):
    return {r[0] for r in c.execute(f"SELECT DISTINCT tenant_id FROM {table}")}


def test_every_tenant_table_is_protected():
    with psycopg.connect(ADMIN_URL) as c:
        with_column = {r[0] for r in c.execute("SELECT table_name FROM information_schema.columns WHERE column_name = 'tenant_id' AND table_schema = 'public'")}
        protected = {r[0] for r in c.execute("SELECT relname FROM pg_class WHERE relrowsecurity")}
        first_in_key = {r[0] for r in c.execute(
            "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = i.indkey[0] "
            "WHERE i.indisprimary AND a.attname = 'tenant_id'")}
        assert with_column == protected == first_in_key == {*TENANT_TABLES, "cache_entries"}
        assert not c.execute("SELECT 1 FROM pg_roles WHERE rolname LIKE 'tomato_p%' AND (rolsuper OR rolbypassrls) OR rolname = 'tomato_ai' AND (rolsuper OR rolbypassrls)").fetchall()


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_a_session_sees_only_its_tenant(two, table):
    a, b, _ = two
    with session(a) as c:
        assert tenants_seen(c, table) == {a}
        assert c.execute(f"SELECT 1 FROM {table} WHERE tenant_id = %s", (b,)).fetchall() == []
    with session(0) as c:
        assert {a, b} <= tenants_seen(c, table)
    with session() as c:  # a forgotten tenant shows nothing
        assert tenants_seen(c, table) == set()


def test_a_session_cannot_write_to_another_tenant(two):
    a, b, _ = two
    for sql in ("INSERT INTO prompts (tenant_id, prompt_id, name) VALUES (%s, 'x', 'n')",
                "INSERT INTO api_keys (tenant_id, key_id, key_hash) VALUES (%s, 'x', 'x')",
                "INSERT INTO tenant_members VALUES (%s, 1, 'owner')",
                "UPDATE prompts SET tenant_id = %s WHERE prompt_id = 'p'"):
        with pytest.raises((errors.InsufficientPrivilege, errors.ForeignKeyViolation)), session(a) as c:
            c.execute(sql, (b,))
    with session(a) as c:
        assert c.execute("UPDATE tenants SET tok_limit = 0 WHERE tenant_id = %s", (b,)).rowcount == 0


def test_a_row_cannot_point_at_another_tenants_row(two):
    a, b, _ = two
    with session(b) as c:
        c.execute("INSERT INTO prompts (tenant_id, prompt_id, name) VALUES (%s, 'only-b', 'n')", (b,))
        c.execute("INSERT INTO prompt_versions (tenant_id, prompt_id, version, template) VALUES (%s, 'only-b', 1, 't')", (b,))
    with pytest.raises(errors.ForeignKeyViolation), session(a) as c:
        c.execute("INSERT INTO datasets (tenant_id, dataset_id, name, prompt_id) VALUES (%s, 'x', 'n', 'only-b')", (a,))


def test_the_tenant_does_not_leak_to_the_next_transaction(two):
    with psycopg.connect(PLATFORM_URL) as c:  # one pooled connection
        with c.transaction():
            c.execute("SELECT set_config('app.tenant_id', %s, true)", (str(two[0]),))
            assert tenants_seen(c, "prompts") == {two[0]}
        with c.transaction():
            assert tenants_seen(c, "prompts") == set()


def test_a_person_can_list_their_own_teams_before_choosing_one(two):
    a, _, user = two
    with session(user=user) as c:
        assert tenants_seen(c, "tenant_members") == tenants_seen(c, "tenants") == {a}
        assert c.execute("DELETE FROM tenant_members").rowcount == 0
        assert tenants_seen(c, "prompts") == set()


def test_cached_answers_never_cross_tenants(two):
    a, b, _ = two
    for tenant, seen in ((a, {a}), (b, {b}), (0, set()), (None, set())):
        with session(tenant, url=AI_URL) as c:
            assert tenants_seen(c, "cache_entries") == seen


def test_ai_service_cannot_read_people_keys_or_budgets(two):
    for table in ("users", "api_keys", "tenants", "user_links", "budgets"):
        with pytest.raises(errors.InsufficientPrivilege), session(two[0], url=AI_URL) as c:
            c.execute(f"SELECT * FROM {table}")
    with pytest.raises(errors.InsufficientPrivilege), session(0) as c:
        c.execute("SELECT * FROM cache_entries")


def test_logs_cannot_be_rewritten(two):
    for sql in ("UPDATE audit_events SET action = 'y'", "DELETE FROM audit_events", "UPDATE usage_events SET tokens = 0", "DELETE FROM usage_events",
                "TRUNCATE audit_events", "ALTER TABLE prompts DISABLE ROW LEVEL SECURITY", "SET ROLE tomato_owner"):
        with pytest.raises(errors.InsufficientPrivilege), session(0) as c:
            c.execute(sql)


def test_there_is_one_root_and_it_stays(two):
    with session(0) as c:
        root, other = (c.execute("INSERT INTO users (email) VALUES (%s) RETURNING user_id", (f"root{i}-{two[0]}@x.io",)).fetchone()[0] for i in range(2))
        c.execute("UPDATE users SET is_admin = true, is_root = true WHERE user_id = %s", (root,))
    for sql, args, error in (
        ("UPDATE users SET is_admin = true, is_root = true WHERE user_id = %s", (other,), errors.UniqueViolation),
        ("UPDATE users SET is_root = false WHERE user_id = %s", (root,), errors.RaiseException),
        ("UPDATE users SET status = 'disabled' WHERE user_id = %s", (root,), errors.CheckViolation),
        ("UPDATE users SET is_admin = false WHERE user_id = %s", (root,), errors.CheckViolation)):
        with pytest.raises(error), session(0) as c:
            c.execute(sql, args)


def test_usage_counts_each_event_once_even_in_parallel(two):
    tenant = two[1]

    def charge(n):
        with session(tenant) as c:  # every request is delivered twice
            c.execute("INSERT INTO usage_events (tenant_id, request_id, kind, tokens, cost_micro) VALUES (%s, %s, 'charge', 7, 3) ON CONFLICT DO NOTHING",
                      (tenant, f"q{n // 2}"))

    def used():
        with session(tenant) as c:
            return c.execute("SELECT tok_used, inr_used_micro FROM budgets").fetchone()

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(charge, range(100)))
    assert used() == (10 + 50 * 7, 5 + 50 * 3)
    with session(tenant) as c:
        for _ in range(2):
            c.execute("INSERT INTO usage_events (tenant_id, request_id, kind, tokens, cost_micro) VALUES (%s, 'q1', 'refund', 7, 3) ON CONFLICT DO NOTHING", (tenant,))
    assert used() == (10 + 49 * 7, 5 + 49 * 3)
    with session(tenant) as c:
        c.execute("INSERT INTO usage_events (tenant_id, request_id, kind) VALUES (%s, 'reset-1', 'reset')", (tenant,))
        c.execute("INSERT INTO usage_events (tenant_id, request_id, kind, tokens) VALUES (%s, 'm1', 'refund', 99)", (tenant,))
    assert used() == (0, 0)


def test_an_active_prompt_version_must_exist(two):
    with pytest.raises(errors.ForeignKeyViolation), session(two[0]) as c:
        c.execute("UPDATE prompts SET active_version = 9")
        c.commit()
