"""
Refund resolution agent.

A tool-calling LLM agent that investigates failed requests and issues
refunds. It is a LangGraph graph of two steps that take turns:

    START -> model -> tools -> model -> ... -> END

The model step asks the LLM through the gateway (dog-fooding the platform),
the tools step runs the tools it asked for on the platform's own store.

Requires TOMATO_AGENT_API_KEY to be set to a valid team API key so the
agent's LLM calls go through the full gateway pipeline.
"""

from __future__ import annotations

import json
import secrets

import httpx
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from .agent_tools import refund_tools
from .refund_agent import RefundAgent
from .stores import OrderStore, TeamStore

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
    def __init__(
        self, orders: OrderStore, teams: TeamStore, refunds: RefundAgent, gateway_url: str, api_key: str, model: str,
    ):
        self._orders = orders
        self._teams = teams
        self._refunds = refunds
        self._client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS)
        # No retries here: the gateway already tries every provider.
        self._llm = ChatOpenAI(
            model=model, base_url=f"{gateway_url}/v1", api_key=api_key, max_retries=0, http_async_client=self._client,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def chat(self, user_message: str, tenant_id: int, *, may_refund: bool) -> dict:
        """Answer for one team."""
        trace_id = f"agent-{secrets.token_hex(8)}"
        tools = refund_tools(self._orders, self._teams, self._refunds, tenant_id, may_refund=may_refund)
        llm = self._llm.bind_tools(tools).bind(extra_headers={TRACE_HEADER: trace_id})

        async def ask_model(state: MessagesState) -> dict:
            return {"messages": [_with_readable_calls(await llm.ainvoke(state["messages"]))]}

        graph = StateGraph(MessagesState)
        graph.add_node("model", ask_model)
        graph.add_node("tools", ToolNode(tools))
        graph.add_edge(START, "model")
        graph.add_conditional_edges("model", _next_step, ["tools", END])
        graph.add_edge("tools", "model")

        messages = (await graph.compile().ainvoke({"messages": [
            SystemMessage(SYSTEM_PROMPT),
            HumanMessage(f"[Context: operating on team {tenant_id}]\n\n{user_message}"),
        ]}))["messages"]
        answer = messages[-1]
        return {
            "response": answer.text, "tool_calls": _tool_log(messages),
            "usage": answer.response_metadata.get("token_usage"), "trace_id": trace_id,
        }


def _next_step(state: MessagesState) -> str:
    """Run the tools the model asked for, until it asks for none or has had its rounds."""
    rounds = sum(isinstance(m, AIMessage) for m in state["messages"])
    return "tools" if state["messages"][-1].tool_calls and rounds <= MAX_TOOL_ROUNDS else END


def _with_readable_calls(message: AIMessage) -> AIMessage:
    """A call whose arguments are not valid JSON is run without any, so the model is told what is missing."""
    unreadable = [{"name": c["name"], "args": {}, "id": c["id"]} for c in message.invalid_tool_calls]
    return message.model_copy(update={"tool_calls": message.tool_calls + unreadable, "invalid_tool_calls": []})


def _tool_log(messages: list[AnyMessage]) -> list[dict]:
    """Which tools ran, with what, and what came back."""
    log, calls = [], {}
    for message in messages:
        if isinstance(message, AIMessage):
            calls = {call["id"]: call for call in message.tool_calls}
        elif isinstance(message, ToolMessage):
            failed = message.status == "error"
            result = {"error": message.text} if failed else json.loads(message.text)
            log.append({"tool": message.name, "args": calls[message.tool_call_id]["args"], "result": result})
    return log
