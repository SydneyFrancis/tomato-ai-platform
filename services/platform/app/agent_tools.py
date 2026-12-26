"""The tools of the refund resolution agent.

The model sees each function's name, docstring and parameters. It never sees the team: that is fixed when the tools
are made for one question, so the model cannot reach another one.
"""

from typing import Annotated

from langchain_core.tools import BaseTool, tool
from pydantic import Field

from .refund_agent import RefundAgent
from .stores import OrderStore, TeamStore

Count = Annotated[int, Field(gt=0, le=200, description="How many to return at most")]


def refund_tools(
    orders: OrderStore, teams: TeamStore, refunds: RefundAgent, tenant_id: int, *, may_refund: bool,
) -> list[BaseTool]:
    @tool
    async def lookup_order(order_id: Annotated[str, Field(description="The order ID, e.g. ORD-1001")]) -> dict:
        """Look up a specific order by order ID. Returns customer, product, amount, status and date."""
        return await orders.get_order(tenant_id, order_id) or {"error": "order not found"}

    @tool
    async def list_orders(
        status: Annotated[str | None, Field(description="pending, shipped, delivered, cancelled or returned")] = None,
        limit: Count = 20,
    ) -> dict:
        """List recent orders, optionally filtered by status."""
        return {"orders": await orders.list_orders(tenant_id, status, limit)}

    @tool
    async def lookup_team() -> dict:
        """Get the team's info: name, status, budget limits, current usage, and routing policy."""
        return await teams.get_team(tenant_id) or {"error": "team not found"}

    @tool
    async def search_failed_requests(count: Count = 50) -> dict:
        """Search recent traces for failed requests (status 500 or 502) that may warrant a refund."""
        return {"failed_requests": await refunds.failed_requests(tenant_id, count)}

    @tool
    async def issue_refund(
        tokens: Annotated[int, Field(gt=0, description="Number of tokens to refund")],
        reason: Annotated[str, Field(description="Why the refund is warranted")],
    ) -> dict:
        """Issue a token refund to the team. Only call after confirming failed requests."""
        if not may_refund:
            return {"error": "only an admin may issue refunds"}
        return await refunds.manual_refund(tenant_id, tokens, reason)

    @tool
    async def list_refund_history(count: Count = 20) -> dict:
        """List recent refunds issued to the team."""
        return {"refunds": await refunds.list_refunds([tenant_id], count)}

    return [lookup_order, list_orders, lookup_team, search_failed_requests, issue_refund, list_refund_history]
