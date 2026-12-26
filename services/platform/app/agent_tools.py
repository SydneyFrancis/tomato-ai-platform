"""The tools the refund resolution agent may call, as OpenAI function definitions."""


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    """An OpenAI function definition."""
    parameters = {"type": "object", "properties": properties}
    if required:
        parameters["required"] = required
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}


TOOLS = [
    _tool(
        "lookup_order",
        "Look up a specific order by order ID. Returns customer, product, amount, status and date.",
        {
            "order_id": {"type": "string", "description": "The order ID, e.g. ORD-1001"},
        },
        required=["order_id"],
    ),
    _tool(
        "list_orders",
        "List recent orders, optionally filtered by status (pending, shipped, delivered, cancelled, returned).",
        {
            "status": {"type": "string", "description": "Filter by order status"},
            "limit": {"type": "integer", "description": "Max orders to return", "default": 20},
        },
    ),
    _tool(
        "lookup_team",
        "Get the team's info: name, status, budget limits, current usage, and routing policy.",
        {
        },
    ),
    _tool(
        "search_failed_requests",
        "Search recent traces for failed requests (status 500 or 502) that may warrant a refund.",
        {
            "count": {"type": "integer", "description": "Max traces to scan", "default": 50},
        },
    ),
    _tool(
        "issue_refund",
        "Issue a token refund to the team. Only call after confirming failed requests.",
        {
            "tokens": {"type": "integer", "description": "Number of tokens to refund"},
            "reason": {"type": "string", "description": "Why the refund is warranted"},
        },
        required=["tokens", "reason"],
    ),
    _tool(
        "list_refund_history",
        "List recent refunds issued to the team.",
        {
            "count": {"type": "integer", "default": 20},
        },
    ),
]
