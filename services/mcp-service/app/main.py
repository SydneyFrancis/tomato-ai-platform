"""MCP service: read-only access to the Tomato platform data.

Exposes two interfaces:
  1. HTTP REST API for direct tool invocation (GET /tools, POST /tools/{name})
  2. MCP JSON-RPC endpoint (POST /mcp) for Model Context Protocol clients
"""

import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request

from .config import Settings
from .database import connect
from .tools import (
    TOOL_DEFINITIONS,
    get_analytics,
    get_eval_results,
    get_experiment_metrics,
    get_team_stats,
    get_traces,
    list_tables,
    sql_query,
)

log = logging.getLogger(__name__)

settings = Settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with connect(settings.database_url, settings.redis_url) as (session_factory, rdb):
        app.state.sf = session_factory
        app.state.rdb = rdb
        log.info("mcp-service ready (read-only postgres + redis)")
        yield


app = FastAPI(title="Tomato MCP Service", lifespan=lifespan)


def _check_token(authorization: str | None) -> None:
    if not settings.internal_token:
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing authorization")
    if authorization[7:] != settings.internal_token:
        raise HTTPException(403, "invalid token")


# ── HTTP REST API ───────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "service": "mcp-service"}


@app.get("/tools")
async def list_tools(authorization: str | None = Header(None)):
    _check_token(authorization)
    return {"tools": TOOL_DEFINITIONS}


@app.post("/tools/{tool_name}")
async def invoke_tool(
    tool_name: str,
    request: Request,
    authorization: str | None = Header(None),
):
    _check_token(authorization)
    body = await request.json() if await request.body() else {}
    return await _dispatch(tool_name, body)


# ── MCP JSON-RPC endpoint ──────────────────────────────────────────

@app.post("/mcp")
async def mcp_jsonrpc(request: Request, authorization: str | None = Header(None)):
    _check_token(authorization)
    body = await request.json()
    method = body.get("method", "")
    req_id = body.get("id")
    params = body.get("params", {})

    if method == "initialize":
        return _jsonrpc_ok(req_id, {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "tomato-mcp", "version": "1.0.0"},
        })
    if method == "tools/list":
        mcp_tools = []
        for td in TOOL_DEFINITIONS:
            mcp_tools.append({
                "name": td["name"],
                "description": td["description"],
                "inputSchema": td["parameters"],
            })
        return _jsonrpc_ok(req_id, {"tools": mcp_tools})
    if method == "tools/call":
        name = params.get("name", "")
        arguments = params.get("arguments", {})
        result = await _dispatch(name, arguments)
        return _jsonrpc_ok(req_id, {
            "content": [{"type": "text", "text": json.dumps(result, default=str)}],
        })
    if method == "notifications/initialized":
        return _jsonrpc_ok(req_id, {})
    return _jsonrpc_error(req_id, -32601, f"method not found: {method}")


def _jsonrpc_ok(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


# ── Tool dispatch ───────────────────────────────────────────────────

async def _dispatch(tool_name: str, params: dict):
    sf = app.state.sf
    rdb = app.state.rdb
    if tool_name == "sql_query":
        return await sql_query(sf, params.get("query", ""), params.get("tenant_id"), params.get("limit", 50))
    if tool_name == "list_tables":
        return await list_tables(sf)
    if tool_name == "get_traces":
        return await get_traces(
            rdb,
            tenant_id=params.get("tenant_id", 0),
            count=params.get("count", 50),
            model=params.get("model"),
            provider=params.get("provider"),
            status_code=params.get("status_code"),
            since_seconds=params.get("since_seconds"),
            prompt_contains=params.get("prompt_contains"),
            response_contains=params.get("response_contains"),
            trace_id=params.get("trace_id"),
        )
    if tool_name == "get_analytics":
        return await get_analytics(rdb, params.get("tenant_id", 0), params.get("window_seconds", 3600))
    if tool_name == "get_eval_results":
        return await get_eval_results(sf, params.get("tenant_id", 0), params.get("run_id"), params.get("limit", 50))
    if tool_name == "get_team_stats":
        tid = params.get("tenant_id")
        if tid is None:
            return {"error": "tenant_id is required"}
        return await get_team_stats(sf, rdb, tid)
    if tool_name == "get_experiment_metrics":
        tid = params.get("tenant_id")
        eid = params.get("experiment_id")
        if tid is None or eid is None:
            return {"error": "tenant_id and experiment_id are required"}
        return await get_experiment_metrics(sf, rdb, tid, eid)
    return {"error": f"unknown tool: {tool_name}"}
