"""
Refund resolution agent.

A tool-calling LLM agent that investigates failed requests and issues
refunds. Sends chat completions through the gateway (dog-fooding the
platform) and executes tools against the platform's own store.

Requires TOMATO_AGENT_API_KEY to be set to a valid team API key so the
agent's LLM calls go through the full gateway pipeline.
"""

from __future__ import annotations

import json
import secrets
from typing import Any

import httpx

from .agent_tools import TOOLS
from .refund_agent import RefundAgent
from .store import Store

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
REQUEST_TIMEOUT_SECONDS = 60
# One value for all model calls of a question, so its traces can be found together.
TRACE_HEADER = "X-Tomato-Trace-Id"


class RefundResolutionAgent:
    def __init__(self, store: Store, refunds: RefundAgent, gateway_url: str, api_key: str, model: str):
        self._store = store
        self._refunds = refunds
        self._model = model
        self._client = httpx.AsyncClient(
            base_url=gateway_url, headers={"Authorization": f"Bearer {api_key}"}, timeout=REQUEST_TIMEOUT_SECONDS,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def chat(self, user_message: str, tenant_id: int, *, may_refund: bool) -> dict:
        """Answer for one team. The model cannot name another one: every tool works on tenant_id."""
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"[Context: operating on team {tenant_id}]\n\n{user_message}"},
        ]
        tool_calls_log: list[dict] = []
        trace_id = f"agent-{secrets.token_hex(8)}"

        for _ in range(MAX_TOOL_ROUNDS):
            message, usage = await self._call_llm(messages, trace_id)
            messages.append(message)
            if not message.get("tool_calls"):
                break
            for call in message["tool_calls"]:
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"]["arguments"])
                except json.JSONDecodeError:
                    args = {}
                result = await self._execute_tool(name, args, tenant_id, may_refund=may_refund)
                tool_calls_log.append({"tool": name, "args": args, "result": result})
                messages.append({
                    "role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, default=str),
                })
        else:
            message, usage = await self._call_llm(messages, trace_id)

        return {"response": message.get("content", ""), "tool_calls": tool_calls_log, "usage": usage, "trace_id": trace_id}

    async def _call_llm(self, messages: list[dict], trace_id: str) -> tuple[dict, dict | None]:
        """The assistant's message and the token usage."""
        resp = await self._client.post(
            "/v1/chat/completions", json={"model": self._model, "messages": messages, "tools": TOOLS},
            headers={TRACE_HEADER: trace_id},
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("choices", [{}])[0].get("message", {}), data.get("usage")

    async def _execute_tool(self, name: str, args: dict, tenant_id: int, *, may_refund: bool) -> Any:
        match name:
            case "lookup_order":
                order = await self._store.get_order(tenant_id, args.get("order_id", ""))
                return order or {"error": "order not found"}
            case "list_orders":
                return await self._store.list_orders(tenant_id, args.get("status"), args.get("limit", 20))
            case "lookup_team":
                return await self._store.get_team(tenant_id) or {"error": "team not found"}
            case "search_failed_requests":
                return await self._refunds.failed_requests(tenant_id, args.get("count", 50))
            case "issue_refund" if not may_refund:
                return {"error": "only an admin may issue refunds"}
            case "issue_refund" if not isinstance(args.get("tokens"), int) or args["tokens"] <= 0:
                return {"error": "tokens must be a positive number"}
            case "issue_refund":
                return await self._refunds.manual_refund(tenant_id, args["tokens"], args.get("reason", ""))
            case "list_refund_history":
                return await self._refunds.list_refunds([tenant_id], args.get("count", 20))
            case _:
                return {"error": f"unknown tool: {name}"}
