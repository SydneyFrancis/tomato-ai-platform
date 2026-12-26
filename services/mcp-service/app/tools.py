"""MCP tool implementations: read-only SQL, trace filtering, analytics, eval results.

Each tool function takes typed parameters and returns a dict suitable for JSON
serialisation. All database access is read-only.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import redis.asyncio as aioredis
import sqlparse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .config import MAX_SQL_ROWS, PLATFORM_TENANT, SQL_BLOCKED_KEYWORDS, TRACE_STREAM_PREFIX

SCHEMA_QUERY = text("""
    SELECT table_name, column_name, data_type, is_nullable
    FROM information_schema.columns
    WHERE table_schema = 'public'
    ORDER BY table_name, ordinal_position
""")

TOOL_DEFINITIONS = [
    {
        "name": "sql_query",
        "description": (
            "Execute a read-only SQL query against the Tomato platform database. "
            "Only SELECT statements are allowed. Results are limited to 100 rows. "
            "Available tables: tenants, users, tenant_members, api_keys, model_prices, "
            "prompts, prompt_versions, datasets, dataset_cases, eval_runs, eval_results, "
            "audit_events, server_meta."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "SQL SELECT query to execute"},
                "tenant_id": {"type": "integer", "description": "Tenant ID for RLS scope (optional)"},
                "limit": {"type": "integer", "description": "Max rows to return (1-100, default 50)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_tables",
        "description": "List all database tables and their column schemas for query planning.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "get_traces",
        "description": (
            "Read trace events from the platform's observability stream. "
            "Supports filtering by tenant, model, provider, status code, time window, "
            "and prompt/response content (substring match on first 200 chars). "
            "Each trace contains: request_id, tenant_id, provider, model, status, "
            "latency_ms, prompt_tokens, completion_tokens, prompt_preview, response_preview, timestamp."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tenant_id": {"type": "integer", "description": "Filter by tenant (0 = all tenants)"},
                "count": {"type": "integer", "description": "Number of traces to return (default 50)"},
                "model": {"type": "string", "description": "Filter by model name (e.g. gpt-4o-mini)"},
                "provider": {"type": "string", "description": "Filter by provider (openai, gemini)"},
                "status_code": {"type": "integer", "description": "Filter by HTTP status code"},
                "since_seconds": {"type": "integer", "description": "Only traces from last N seconds"},
                "prompt_contains": {"type": "string", "description": "Filter traces where prompt preview contains this text (case-insensitive)"},
                "response_contains": {"type": "string", "description": "Filter traces where response preview contains this text (case-insensitive)"},
                "trace_id": {"type": "string", "description": "Filter by trace ID to get all calls in an agentic loop"},
            },
        },
    },
    {
        "name": "get_analytics",
        "description": (
            "Compute latency percentiles (p50/p95/p99), error rates, and request "
            "distribution by model and provider over a time window."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tenant_id": {"type": "integer", "description": "Scope to tenant (0 = all)"},
                "window_seconds": {"type": "integer", "description": "Time window in seconds (default 3600)"},
            },
        },
    },
    {
        "name": "get_eval_results",
        "description": (
            "Query evaluation run results including accuracy, safety, truthfulness, "
            "and judge scores. Optionally filter to a specific run."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tenant_id": {"type": "integer", "description": "Tenant that owns the eval runs"},
                "run_id": {"type": "string", "description": "Specific eval run ID (optional)"},
                "limit": {"type": "integer", "description": "Max results to return (default 50)"},
            },
            "required": ["tenant_id"],
        },
    },
    {
        "name": "get_team_stats",
        "description": (
            "Get a team's budget usage, token consumption, rate limit config, "
            "and trace event count."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tenant_id": {"type": "integer", "description": "Team's tenant ID"},
            },
            "required": ["tenant_id"],
        },
    },
    {
        "name": "get_experiment_metrics",
        "description": (
            "Get A/B experiment metrics: per-variant request count, error rate, "
            "latency percentiles (p50/p95), and total tokens."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tenant_id": {"type": "integer", "description": "Tenant that owns the experiment"},
                "experiment_id": {"type": "string", "description": "Experiment ID"},
            },
            "required": ["tenant_id", "experiment_id"],
        },
    },
]


def _validate_sql(sql: str) -> str | None:
    parsed = sqlparse.parse(sql)
    if not parsed:
        return "empty query"
    if len(parsed) > 1:
        return "only one statement allowed"
    stmt = parsed[0]
    if stmt.get_type() != "SELECT":
        return "only SELECT queries are allowed"
    upper = sql.upper()
    for kw in SQL_BLOCKED_KEYWORDS:
        if re.search(rf"\b{kw}\b", upper):
            return f"blocked keyword: {kw}"
    return None


async def sql_query(
    sf: async_sessionmaker[AsyncSession],
    query: str,
    tenant_id: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Execute a read-only SQL query with guardrails."""
    error = _validate_sql(query)
    if error:
        return {"error": error}
    limit = min(max(1, limit), MAX_SQL_ROWS)
    if not re.search(r"\bLIMIT\b", query, re.IGNORECASE):
        query = f"{query.rstrip().rstrip(';')} LIMIT {limit}"
    try:
        safe_tid = int(tenant_id) if tenant_id is not None else None
    except (ValueError, TypeError):
        return {"error": "tenant_id must be an integer"}
    async with sf() as session:
        await session.execute(text("SET default_transaction_read_only = on"))
        if safe_tid is not None and safe_tid > 0:
            await session.execute(
                text("SELECT set_config('app.tenant_id', :tid, true)"),
                {"tid": str(safe_tid)},
            )
        try:
            result = await session.execute(text(query))
            columns = list(result.keys())
            rows = [dict(zip(columns, row)) for row in result.fetchall()]
        except Exception as exc:
            return {"error": str(exc)}
    return {"columns": columns, "rows": rows, "row_count": len(rows)}


async def list_tables(sf: async_sessionmaker[AsyncSession]) -> dict[str, Any]:
    """Return all public tables and their columns."""
    async with sf() as session:
        await session.execute(text("SET default_transaction_read_only = on"))
        result = await session.execute(SCHEMA_QUERY)
        rows = result.fetchall()
    tables: dict[str, list[dict]] = {}
    for table_name, col_name, data_type, nullable in rows:
        tables.setdefault(table_name, []).append({
            "column": col_name,
            "type": data_type,
            "nullable": nullable == "YES",
        })
    return {"tables": tables}


async def get_traces(
    rdb: aioredis.Redis,
    tenant_id: int = PLATFORM_TENANT,
    count: int = 50,
    model: str | None = None,
    provider: str | None = None,
    status_code: int | None = None,
    since_seconds: int | None = None,
    prompt_contains: str | None = None,
    response_contains: str | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """Read trace events from Redis streams with filtering.

    Supports content-based filtering via prompt_contains and response_contains,
    which match against the prompt_preview and response_preview fields stored
    in traces (first 200 chars of the last user message and assistant response).
    """
    since_ms = str(int((time.time() - since_seconds) * 1000)) if since_seconds else "-"
    if tenant_id == PLATFORM_TENANT:
        tenants_raw = await rdb.hgetall("tenants")
        tids = [PLATFORM_TENANT, *[int(t) for t in tenants_raw]]
    else:
        tids = [tenant_id]

    fetch_count = count * 4 if (prompt_contains or response_contains) else count * 2
    raw_events: list[tuple[str, dict]] = []
    for tid in tids:
        entries = await rdb.xrevrange(f"{TRACE_STREAM_PREFIX}{tid}", min=since_ms, count=fetch_count)
        for entry_id, fields in entries:
            try:
                ev = json.loads(fields.get("data") or fields.get("event") or "")
                raw_events.append((entry_id, ev))
            except (json.JSONDecodeError, TypeError):
                continue

    raw_events.sort(key=lambda e: tuple(map(int, e[0].split("-"))), reverse=True)

    prompt_lower = prompt_contains.lower() if prompt_contains else None
    response_lower = response_contains.lower() if response_contains else None

    filtered = []
    for entry_id, ev in raw_events:
        if trace_id and ev.get("trace_id") != trace_id:
            continue
        if model and ev.get("model") != model:
            continue
        if provider and ev.get("provider") != provider:
            continue
        if status_code is not None and int(ev.get("status", 0)) != status_code:
            continue
        if prompt_lower:
            preview = (ev.get("prompt_preview") or "").lower()
            if prompt_lower not in preview:
                continue
        if response_lower:
            preview = (ev.get("response_preview") or "").lower()
            if response_lower not in preview:
                continue
        filtered.append({**ev, "_id": entry_id})
        if len(filtered) >= count:
            break

    return {
        "traces": filtered,
        "count": len(filtered),
        "filters": {
            "tenant_id": tenant_id,
            "model": model,
            "provider": provider,
            "status_code": status_code,
            "since_seconds": since_seconds,
            "prompt_contains": prompt_contains,
            "response_contains": response_contains,
            "trace_id": trace_id,
        },
    }


async def get_analytics(
    rdb: aioredis.Redis,
    tenant_id: int = PLATFORM_TENANT,
    window_seconds: int = 3600,
) -> dict[str, Any]:
    """Compute latency percentiles and error rates over a time window."""
    since_ms = str(int((time.time() - window_seconds) * 1000))
    if tenant_id == PLATFORM_TENANT:
        tenants_raw = await rdb.hgetall("tenants")
        tids = [PLATFORM_TENANT, *[int(t) for t in tenants_raw]]
    else:
        tids = [tenant_id]

    events: list[dict] = []
    for tid in tids:
        entries = await rdb.xrevrange(f"{TRACE_STREAM_PREFIX}{tid}", min=since_ms)
        for _, fields in entries:
            try:
                events.append(json.loads(fields.get("data") or fields.get("event") or ""))
            except (json.JSONDecodeError, TypeError):
                continue

    latencies: list[float] = []
    total = errors = 0
    per_model: dict[str, int] = {}
    per_provider: dict[str, int] = {}

    for ev in events:
        if "latency_ms" not in ev:
            continue
        total += 1
        lat = float(ev["latency_ms"])
        latencies.append(lat)
        if int(ev.get("status", 0)) >= 400:
            errors += 1
        m = ev.get("model", "unknown")
        per_model[m] = per_model.get(m, 0) + 1
        p = ev.get("provider", "unknown")
        per_provider[p] = per_provider.get(p, 0) + 1

    def pct(arr: list[float], p: float) -> float:
        if not arr:
            return 0.0
        s = sorted(arr)
        idx = int(len(s) * p / 100)
        return round(s[min(idx, len(s) - 1)], 1)

    return {
        "window_seconds": window_seconds,
        "total_requests": total,
        "total_errors": errors,
        "error_rate": round(errors / total * 100, 1) if total else 0,
        "latency": {"p50": pct(latencies, 50), "p95": pct(latencies, 95), "p99": pct(latencies, 99)},
        "by_model": per_model,
        "by_provider": per_provider,
    }


async def get_eval_results(
    sf: async_sessionmaker[AsyncSession],
    tenant_id: int,
    run_id: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Query eval run results with scores."""
    limit = min(max(1, limit), MAX_SQL_ROWS)
    async with sf() as session:
        await session.execute(text("SET default_transaction_read_only = on"))
        if run_id:
            result = await session.execute(text(
                "SELECT r.run_id, r.prompt_id, r.dataset_id, r.status, r.versions, r.models, "
                "       r.created_at, r.finished_at, "
                "       res.case_index, res.version, res.model, res.output, "
                "       res.accuracy, res.safety_score, res.truthfulness_score, "
                "       res.judge_score, res.latency_ms, res.prompt_tokens, "
                "       res.completion_tokens, res.error "
                "FROM eval_runs r LEFT JOIN eval_results res "
                "  ON r.tenant_id = res.tenant_id AND r.run_id = res.run_id "
                "WHERE r.tenant_id = :tid AND r.run_id = :rid "
                "ORDER BY res.case_index, res.version, res.model "
                f"LIMIT {limit}"
            ), {"tid": tenant_id, "rid": run_id})
        else:
            result = await session.execute(text(
                "SELECT run_id, prompt_id, dataset_id, status, versions, models, "
                "       created_at, finished_at "
                "FROM eval_runs WHERE tenant_id = :tid "
                "ORDER BY created_at DESC "
                f"LIMIT {limit}"
            ), {"tid": tenant_id})
        columns = list(result.keys())
        rows = [dict(zip(columns, row)) for row in result.fetchall()]
    for row in rows:
        for k, v in row.items():
            if hasattr(v, "isoformat"):
                row[k] = v.isoformat()
    return {"results": rows, "count": len(rows)}


async def get_team_stats(
    sf: async_sessionmaker[AsyncSession],
    rdb: aioredis.Redis,
    tenant_id: int,
) -> dict[str, Any]:
    """Get budget usage, token counts, and config for a team."""
    async with sf() as session:
        await session.execute(text("SET default_transaction_read_only = on"))
        result = await session.execute(text(
            "SELECT tenant_id, name, status, tok_limit, inr_limit_micro, routing_policy "
            "FROM tenants WHERE tenant_id = :tid"
        ), {"tid": tenant_id})
        row = result.fetchone()
    if not row:
        return {"error": f"tenant {tenant_id} not found"}
    team = dict(zip(result.keys(), row))
    budget = await rdb.hgetall(f"bud:{tenant_id}")
    team["tok_used"] = int(budget.get("tok_used", 0))
    team["inr_used_micro"] = int(budget.get("inr_used_micro", 0))
    trace_count = await rdb.xlen(f"{TRACE_STREAM_PREFIX}{tenant_id}")
    team["trace_event_count"] = trace_count
    return {"team": team}


async def get_experiment_metrics(
    sf: async_sessionmaker[AsyncSession],
    rdb: aioredis.Redis,
    tenant_id: int,
    experiment_id: str,
) -> dict[str, Any]:
    """Get per-variant metrics for an A/B experiment."""
    async with sf() as session:
        await session.execute(text("SET default_transaction_read_only = on"))
        exp = (await session.execute(text(
            "SELECT experiment_id, name, status, traffic_pct, variant_a, variant_b "
            "FROM ab_experiments WHERE tenant_id = :tid AND experiment_id = :eid"
        ), {"tid": tenant_id, "eid": experiment_id})).fetchone()
        if not exp:
            return {"error": f"experiment {experiment_id} not found for tenant {tenant_id}"}
        metrics = (await session.execute(text("""
            SELECT variant,
                   count(*) AS requests,
                   count(*) FILTER (WHERE status >= 400) AS errors,
                   percentile_cont(0.50) WITHIN GROUP (ORDER BY latency_ms) AS p50,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95,
                   sum(prompt_tokens + completion_tokens) AS total_tokens
            FROM request_traces
            WHERE tenant_id = :tid AND experiment_id = :eid AND variant IS NOT NULL
            GROUP BY variant ORDER BY variant
        """), {"tid": tenant_id, "eid": experiment_id})).fetchall()
    experiment = dict(zip(["experiment_id", "name", "status", "traffic_pct", "variant_a", "variant_b"], exp))
    return {
        "experiment": experiment,
        "metrics": {
            row[0]: {
                "requests": row[1], "errors": row[2],
                "error_rate": round(row[2] / max(row[1], 1), 4),
                "p50_ms": round(row[3], 1) if row[3] else 0,
                "p95_ms": round(row[4], 1) if row[4] else 0,
                "total_tokens": row[5] or 0,
            }
            for row in metrics
        },
    }
