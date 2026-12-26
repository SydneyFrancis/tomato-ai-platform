"""MCP service: read-only access to the Tomato platform data.

Exposes two interfaces:
  1. HTTP REST API for direct tool invocation (GET /tools, POST /tools/{name})
  2. MCP JSON-RPC endpoint (POST /mcp) for Model Context Protocol clients
"""

import json
import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request

from .config import Settings
from .database import connect
from .tools import TOOLS, ToolContext, call_tool

log = logging.getLogger(__name__)

settings = Settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with connect(settings.database_url, settings.redis_url) as (session_factory, rdb):
        app.state.tools = ToolContext(session_factory, rdb, settings)
        log.info("mcp-service ready (read-only postgres + redis)")
        yield


app = FastAPI(title="Tomato MCP Service", lifespan=lifespan)


def _check_token(authorization: str | None) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing authorization")
    if not secrets.compare_digest(authorization[7:].encode(), settings.internal_token.encode()):
        raise HTTPException(403, "invalid token")


# ── HTTP REST API ───────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "service": "mcp-service"}


@app.get("/tools")
async def list_tools(authorization: str | None = Header(None)):
    _check_token(authorization)
    return {"tools": [{"name": t.name, "description": t.description, "parameters": t.parameters} for t in TOOLS.values()]}


@app.post("/tools/{tool_name}")
async def invoke_tool(
    tool_name: str,
    request: Request,
    authorization: str | None = Header(None),
):
    _check_token(authorization)
    body = await request.json() if await request.body() else {}
    return await call_tool(app.state.tools, tool_name, body)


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
        return _jsonrpc_ok(req_id, {"tools": [
            {"name": t.name, "description": t.description, "inputSchema": t.parameters} for t in TOOLS.values()
        ]})
    if method == "tools/call":
        result = await call_tool(app.state.tools, params.get("name", ""), params.get("arguments", {}))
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
