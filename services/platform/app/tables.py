"""Redis names. Every tenant-owned table has the tenant's number in its name: {table}:{tenant_id}[:{id}].

A tenant is a product team, known everywhere by its number. Numbers are given
once and never reused.
"""

# The number of the platform itself ("All teams"). Teams start at 1.
PLATFORM = 0

# Registry of all tenants: hash of tenant_id -> name. The name is an optional label, stored only here and
# never used to find anything. tenant:{tenant_id} has each one's settings.
TENANTS = "tenants"
# Last number given out.
TENANT_SEQUENCE = "tenant_sequence"


def table(name: str, tenant_id: int, *ids: str | int) -> str:
    if not is_tenant_id(tenant_id):
        raise ValueError("tenant_id must be a number, 0 or higher")
    return ":".join((name, str(tenant_id), *map(str, ids)))


def is_tenant_id(value: object) -> bool:
    return type(value) is int and value >= PLATFORM
