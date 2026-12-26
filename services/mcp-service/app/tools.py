"""The tools: read-only SQL, traces, analytics, eval results.

To add one, write a function under ``@tool``. It gets the ToolContext and the arguments its schema names, and returns
a dict that can become JSON. All database access is read-only.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import redis.asyncio as aioredis
import sqlparse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .config import MAX_SQL_ROWS, PLATFORM_TENANT, SQL_BLOCKED_KEYWORDS, TRACE_STREAM_PREFIX, Settings

NL_TO_SQL_MODEL = "qwen/qwen3.8-27b"
NL_TO_SQL_TIMEOUT_SECONDS = 30
NL_TO_SQL_PROMPT = (
    "You are a SQL expert. Given the following PostgreSQL schema, convert the user's question "
    "into a single SELECT query. Return ONLY the SQL query, no explanation.\n\n"
    "Schema:\n{schema}\n\nQuestion: {question}\n\nSQL:"
)

SCHEMA_QUERY = text("""
    SELECT table_name, column_name, data_type, is_nullable
    FROM information_schema.columns
    WHERE table_schema = 'public'
    ORDER BY table_name, ordinal_position
""")

TOOLS: dict[str, Tool] = {}


@dataclass(frozen=True)
class ToolContext:
    """What a tool may use."""

    sessions: async_sessionmaker[AsyncSession]
    rdb: aioredis.Redis
    settings: Settings


@dataclass(frozen=True)
class Tool:
    """A tool as a model sees it, and the function behind it."""

    name: str
    description: str
    parameters: dict[str, Any]
    run: Callable[..., Awaitable[dict[str, Any]]]


def tool(description: str, properties: dict[str, dict] | None = None, required: tuple[str, ...] = ()) -> Callable:
    """Register the function as a tool with its own name."""
    parameters: dict[str, Any] = {"type": "object", "properties": properties or {}}
    if required:
        parameters["required"] = list(required)

    def register(run: Callable) -> Callable:
        TOOLS[run.__name__] = Tool(run.__name__, description, parameters, run)
        return run

    return register


async def call_tool(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Run a tool with the arguments its schema names. Problems come back as an error the model can read."""
    if name not in TOOLS:
        return {"error": f"unknown tool: {name}"}
    schema = TOOLS[name].parameters
    known = {arg: arguments[arg] for arg in schema["properties"] if arguments.get(arg) is not None}
    if missing := [arg for arg in schema.get("required", []) if arg not in known]:
        return {"error": f"required: {', '.join(missing)}"}
    return await TOOLS[name].run(ctx, **known)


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


@tool(
    description=(
        "Execute a read-only SQL query against the Tomato platform database. "
        "Only SELECT statements are allowed. Results are limited to 100 rows. "
        "Available tables: tenants, users, tenant_members, api_keys, model_prices, "
        "prompts, prompt_versions, datasets, dataset_cases, eval_runs, eval_results, "
        "audit_events, server_meta."
    ),
    properties={
        "query": {"type": "string", "description": "SQL SELECT query to execute"},
        "tenant_id": {"type": "integer", "description": "Tenant ID for RLS scope (optional)"},
        "limit": {"type": "integer", "description": "Max rows to return (1-100, default 50)"},
    },
    required=("query",),
)
async def sql_query(
    ctx: ToolContext,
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
    async with ctx.sessions() as session:
        if safe_tid is not None and safe_tid > 0:
            await session.execute(
                text("SELECT set_config('app.tenant_id', :tid, true)"),
                {"tid": str(safe_tid)},
            )
        try:
            result = await session.execute(text(query))
            columns = list(result.keys())
            rows = [dict(zip(columns, row, strict=True)) for row in result.fetchall()]
        except Exception as exc:
            return {"error": str(exc)}
    return {"columns": columns, "rows": rows, "row_count": len(rows)}


@tool(
    description="List all database tables and their column schemas for query planning.",
)
async def list_tables(ctx: ToolContext) -> dict[str, Any]:
    """Return all public tables and their columns."""
    async with ctx.sessions() as session:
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


async def _trace_events(
    rdb: aioredis.Redis, tenant_id: int, since_seconds: int | None, count: int | None = None,
) -> list[tuple[str, dict]]:
    """Newest first. Tenant 0 covers every tenant, and count applies to each of them."""
    since = str(int((time.time() - since_seconds) * 1000)) if since_seconds else "-"
    tenants = [tenant_id]
    if tenant_id == PLATFORM_TENANT:
        tenants += [int(t) for t in await rdb.hgetall("tenants")]
    events = []
    for tid in tenants:
        for entry_id, fields in await rdb.xrevrange(f"{TRACE_STREAM_PREFIX}{tid}", min=since, count=count):
            try:
                events.append((entry_id, json.loads(fields.get("data") or fields.get("event") or "")))
            except (json.JSONDecodeError, TypeError):
                continue
    return sorted(events, key=lambda e: tuple(map(int, e[0].split("-"))), reverse=True)


def _contains(event: dict, field: str, wanted: str | None) -> bool:
    return not wanted or wanted.lower() in (event.get(field) or "").lower()


@tool(
    description=(
        "Read trace events from the platform's observability stream. "
        "Supports filtering by tenant, model, provider, status code, time window, "
        "and prompt/response content (substring match on first 200 chars). "
        "Each trace contains: request_id, tenant_id, provider, model, policy, status, latency_ms, "
        "prompt_tokens, completion_tokens, cost_micro (micro-INR), cache_hit, fallback, prompt_preview, "
        "response_preview, ts."
    ),
    properties={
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
)
async def get_traces(
    ctx: ToolContext,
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
    # Some of what is read is filtered out below, more of it when searching in the text.
    fetch_count = count * (4 if prompt_contains or response_contains else 2)
    filtered = [
        {**ev, "_id": entry_id}
        for entry_id, ev in await _trace_events(ctx.rdb, tenant_id, since_seconds, fetch_count)
        if (not trace_id or ev.get("trace_id") == trace_id)
        and (not model or ev.get("model") == model)
        and (not provider or ev.get("provider") == provider)
        and (status_code is None or int(ev.get("status", 0)) == status_code)
        and _contains(ev, "prompt_preview", prompt_contains)
        and _contains(ev, "response_preview", response_contains)
    ][:count]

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


@tool(
    description=(
        "Compute latency percentiles (p50/p95/p99), error rates, and request "
        "distribution by model and provider over a time window."
    ),
    properties={
        "tenant_id": {"type": "integer", "description": "Scope to tenant (0 = all)"},
        "window_seconds": {"type": "integer", "description": "Time window in seconds (default 3600)"},
    },
)
async def get_analytics(
    ctx: ToolContext,
    tenant_id: int = PLATFORM_TENANT,
    window_seconds: int = 3600,
) -> dict[str, Any]:
    """Compute latency percentiles and error rates over a time window."""
    events = [ev for _, ev in await _trace_events(ctx.rdb, tenant_id, window_seconds) if "latency_ms" in ev]
    latencies = sorted(float(ev["latency_ms"]) for ev in events)
    total = len(events)
    errors = sum(int(ev.get("status", 0)) >= 400 for ev in events)

    def percentile(p: int) -> float:
        return round(latencies[min(total * p // 100, total - 1)], 1) if latencies else 0.0

    return {
        "window_seconds": window_seconds,
        "total_requests": total,
        "total_errors": errors,
        "error_rate": round(errors / total * 100, 1) if total else 0,
        "latency": {f"p{p}": percentile(p) for p in (50, 95, 99)},
        "by_model": Counter(ev.get("model") or "none" for ev in events),
        "by_provider": Counter(ev.get("provider") or "none" for ev in events),
    }


@tool(
    description=(
        "Query evaluation run results including accuracy, safety, truthfulness, "
        "and judge scores. Optionally filter to a specific run."
    ),
    properties={
        "tenant_id": {"type": "integer", "description": "Tenant that owns the eval runs"},
        "run_id": {"type": "string", "description": "Specific eval run ID (optional)"},
        "limit": {"type": "integer", "description": "Max results to return (default 50)"},
    },
    required=("tenant_id",),
)
async def get_eval_results(
    ctx: ToolContext,
    tenant_id: int,
    run_id: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Query eval run results with scores."""
    limit = min(max(1, limit), MAX_SQL_ROWS)
    async with ctx.sessions() as session:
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
        rows = [dict(zip(columns, row, strict=True)) for row in result.fetchall()]
    for row in rows:
        for k, v in row.items():
            if hasattr(v, "isoformat"):
                row[k] = v.isoformat()
    return {"results": rows, "count": len(rows)}


@tool(
    description=(
        "Get a team's budget usage, token consumption, rate limit config, "
        "and trace event count."
    ),
    properties={
        "tenant_id": {"type": "integer", "description": "Team's tenant ID"},
    },
    required=("tenant_id",),
)
async def get_team_stats(
    ctx: ToolContext,
    tenant_id: int,
) -> dict[str, Any]:
    """Get budget usage, token counts, and config for a team."""
    async with ctx.sessions() as session:
        result = await session.execute(text(
            "SELECT tenant_id, name, status, tok_limit, inr_limit_micro, routing_policy "
            "FROM tenants WHERE tenant_id = :tid"
        ), {"tid": tenant_id})
        row = result.fetchone()
    if not row:
        return {"error": f"tenant {tenant_id} not found"}
    team = dict(zip(result.keys(), row, strict=True))
    budget = await ctx.rdb.hgetall(f"bud:{tenant_id}")
    team["tok_used"] = int(budget.get("tok_used", 0))
    team["inr_used_micro"] = int(budget.get("inr_used_micro", 0))
    team["trace_event_count"] = await ctx.rdb.xlen(f"{TRACE_STREAM_PREFIX}{tenant_id}")
    return {"team": team}


@tool(
    description=(
        "Convert a natural language question about the platform data into SQL, "
        "execute it, and return the results. Uses the platform's own LLM to translate. "
        "Examples: 'How many requests did team 1 make today?', "
        "'Which model has the highest error rate?', "
        "'Show the top 5 most expensive requests'."
    ),
    properties={
        "question": {"type": "string", "description": "Natural language question about the data"},
        "tenant_id": {"type": "integer", "description": "Tenant ID for RLS scope (optional)"},
    },
    required=("question",),
)
async def nl_to_sql(
    ctx: ToolContext, question: str, tenant_id: int | None = None,
) -> dict[str, Any]:
    """Have a model write the SQL for a question, then run it like any other query, with the same checks."""
    tables = (await list_tables(ctx)).get("tables", {})
    schema = "\n".join(f"  {name}: {', '.join(c['column'] + ' ' + c['type'] for c in cols)}" for name, cols in tables.items())
    prompt = NL_TO_SQL_PROMPT.format(schema=schema, question=question)
    try:
        async with httpx.AsyncClient(timeout=NL_TO_SQL_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                f"{ctx.settings.ai_service_url}/v1/chat/completions",
                headers={"X-Tomato-Internal-Token": ctx.settings.internal_token},
                json={"model": NL_TO_SQL_MODEL, "messages": [{"role": "user", "content": prompt}], "max_tokens": 512, "temperature": 0},
            )
            resp.raise_for_status()
            answer = resp.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return {"error": f"LLM generation failed: {exc}", "question": question}
    query = answer.strip().strip("`").removeprefix("sql").strip()
    return {"question": question, "generated_sql": query, **await sql_query(ctx, query, tenant_id)}


@tool(
    description=(
        "Get A/B experiment metrics: per-variant request count, error rate, "
        "latency percentiles (p50/p95), and total tokens."
    ),
    properties={
        "tenant_id": {"type": "integer", "description": "Tenant that owns the experiment"},
        "experiment_id": {"type": "string", "description": "Experiment ID"},
    },
    required=("tenant_id", "experiment_id"),
)
async def get_experiment_metrics(
    ctx: ToolContext,
    tenant_id: int,
    experiment_id: str,
) -> dict[str, Any]:
    """Get per-variant metrics for an A/B experiment."""
    async with ctx.sessions() as session:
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
    fields = ("experiment_id", "name", "status", "traffic_pct", "variant_a", "variant_b")
    experiment = dict(zip(fields, exp, strict=True))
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
