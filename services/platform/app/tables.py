"""Redis names. Every tenant-owned table has the tenant's number in its name: {table}:{tenant_id}[:{id}].

A tenant is a product team, known everywhere by its number. Numbers are given
once and never reused.
"""

# The number of the platform itself ("All teams"). Teams start at 1.
PLATFORM = 0


def table(name: str, tenant_id: int, *ids: str | int) -> str:
    if not is_tenant_id(tenant_id):
        raise ValueError("tenant_id must be a number, 0 or higher")
    return ":".join((name, str(tenant_id), *map(str, ids)))


def is_tenant_id(value: object) -> bool:
    return type(value) is int and value >= PLATFORM
