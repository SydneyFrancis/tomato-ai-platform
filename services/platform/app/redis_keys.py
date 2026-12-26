"""Redis key construction. Every tenant-scoped key embeds the tenant number:
{prefix}:{tenant_id}[:{id}].

A tenant is a product team, known everywhere by its number. Numbers are given
once and never reused.
"""

import json

PLATFORM = 0
TRACE_STREAM = "trace.events"


def key(name: str, tenant_id: int, *ids: str | int) -> str:
    if not is_tenant_id(tenant_id):
        raise ValueError("tenant_id must be a number, 0 or higher")
    return ":".join((name, str(tenant_id), *map(str, ids)))


def is_tenant_id(value: object) -> bool:
    return type(value) is int and value >= PLATFORM


def parse_trace(fields: dict) -> dict | None:
    """The event in a trace stream entry: ai-service writes it as "data", the gateway as "event"."""
    try:
        return json.loads(fields.get("data") or fields.get("event") or "")
    except (json.JSONDecodeError, TypeError):
        return None
