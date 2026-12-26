"""
Refund resolution agent (M8).

A tool-calling LLM agent that investigates failed requests and issues
refunds. Sends chat completions through the gateway (dog-fooding the
platform) and executes tools against the platform's own store.

Requires TOMATO_AGENT_API_KEY to be set to a valid team API key so the
agent's LLM calls go through the full gateway pipeline.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from .store import Store

log = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are the Tomato AI Platform refund resolution agent. "
    "You help investigate customer refund requests by looking up orders, "
    "checking their status, and issuing refunds when appropriate. "
    "Always look up the order first to verify the claim, then check the team's "
    "failed requests if relevant, before issuing any refund. "
    "Refund policy: returned or cancelled orders get a full refund; "
    "delivered orders do not unless there was a platform error. "
    "Explain your reasoning to the user."
)

MAX_TOOL_ROUNDS = 6

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Look up a specific order by order ID. Returns customer, product, amount, status and date.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string", "description": "The order ID, e.g. ORD-1001"},
                },
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_orders",
            "description": "List recent orders, optionally filtered by status (pending, shipped, delivered, cancelled, returned).",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "Filter by order status"},
                    "limit": {"type": "integer", "description": "Max orders to return", "default": 20},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_team",
            "description": "Get team info: name, status, budget limits, current usage, and routing policy.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tenant_id": {"type": "integer", "description": "The team's tenant ID"},
                },
                "required": ["tenant_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_failed_requests",
            "description": "Search recent traces for failed requests (status 500 or 502) that may warrant a refund.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tenant_id": {"type": "integer", "description": "The team's tenant ID"},
                    "count": {"type": "integer", "description": "Max traces to scan", "default": 50},
                },
                "required": ["tenant_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund",
            "description": "Issue a token refund to a team. Only call after confirming failed requests.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tenant_id": {"type": "integer"},
                    "tokens": {"type": "integer", "description": "Number of tokens to refund"},
                    "reason": {"type": "string", "description": "Why the refund is warranted"},
                },
                "required": ["tenant_id", "tokens", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_refund_history",
            "description": "List recent refunds issued to a team.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tenant_id": {"type": "integer"},
                    "count": {"type": "integer", "default": 20},
                },
                "required": ["tenant_id"],
            },
        },
    },
]


class RefundResolutionAgent:
    def __init__(self, store: Store, gateway_url: str, api_key: str, model: str):
        self._store = store
        self._gateway_url = gateway_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._client = httpx.AsyncClient(timeout=60)

    async def close(self) -> None:
        await self._client.aclose()

    async def chat(self, user_message: str, tenant_id: int) -> dict:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"[Context: operating on team {tenant_id}]\n\n{user_message}"},
        ]
        tool_calls_log: list[dict] = []

        for _ in range(MAX_TOOL_ROUNDS):
            response = await self._call_llm(messages)
            assistant_msg = response.get("choices", [{}])[0].get("message", {})
            messages.append(assistant_msg)

            tool_calls = assistant_msg.get("tool_calls")
            if not tool_calls:
                return {
                    "response": assistant_msg.get("content", ""),
                    "tool_calls": tool_calls_log,
                    "usage": response.get("usage"),
                }

            for tc in tool_calls:
                fn = tc["function"]
                name = fn["name"]
                try:
                    args = json.loads(fn["arguments"])
                except json.JSONDecodeError:
                    args = {}

                result = await self._execute_tool(name, args, tenant_id)
                result_str = json.dumps(result, default=str)
                tool_calls_log.append({"tool": name, "args": args, "result": result})

                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": result_str,
                })

        final = await self._call_llm(messages)
        content = final.get("choices", [{}])[0].get("message", {}).get("content", "")
        return {"response": content, "tool_calls": tool_calls_log, "usage": final.get("usage")}

    async def _call_llm(self, messages: list[dict]) -> dict:
        url = f"{self._gateway_url}/v1/chat/completions"
        body: dict[str, Any] = {"model": self._model, "messages": messages, "tools": TOOLS}
        resp = await self._client.post(
            url,
            json=body,
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
        )
        resp.raise_for_status()
        return resp.json()

    async def _execute_tool(self, name: str, args: dict, context_tenant: int) -> Any:
        tid = args.get("tenant_id", context_tenant)
        if name == "lookup_order":
            order = await self._store.get_order(context_tenant, args.get("order_id", ""))
            return order or {"error": "order not found"}
        if name == "list_orders":
            return await self._store.list_orders(
                context_tenant, status=args.get("status"), limit=args.get("limit", 20),
            )
        if name == "lookup_team":
            return await self._store.get_team(tid) or {"error": "team not found"}
        if name == "search_failed_requests":
            return await self._search_failed(tid, args.get("count", 50))
        if name == "issue_refund":
            return await self._issue_refund(tid, args.get("tokens", 0), args.get("reason", ""))
        if name == "list_refund_history":
            from .refund_agent import RefundAgent
            ra = RefundAgent(self._store.r)
            return await ra.list_refunds([tid], args.get("count", 20))
        return {"error": f"unknown tool: {name}"}

    async def _search_failed(self, tenant_id: int, count: int) -> list[dict]:
        from .redis_keys import key
        raw = await self._store.r.xrevrange(key("trace.events", tenant_id), count=count)
        failures = []
        for entry_id, fields in raw:
            data = fields.get("data") or fields.get("event")
            if not data:
                continue
            try:
                ev = json.loads(data)
            except (json.JSONDecodeError, TypeError):
                continue
            status = ev.get("status", 0)
            if status in (500, 502):
                failures.append({
                    "trace_id": entry_id,
                    "request_id": ev.get("request_id", ""),
                    "status": status,
                    "error_code": ev.get("error_code", ""),
                    "prompt_tokens": ev.get("prompt_tokens", 0),
                    "completion_tokens": ev.get("completion_tokens", 0),
                    "latency_ms": ev.get("latency_ms", 0),
                })
        return failures

    async def _issue_refund(self, tenant_id: int, tokens: int, reason: str) -> dict:
        from .refund_agent import RefundAgent
        ra = RefundAgent(self._store.r)
        return await ra.manual_refund(tenant_id, tokens, reason)
