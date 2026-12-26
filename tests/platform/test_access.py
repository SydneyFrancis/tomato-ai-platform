"""Every /api route, what it needs, and proof that it is enforced."""

import pytest
from fastapi import APIRouter

from app import main
from app.auth import current_session
from app.main import app

ACCESS = {
    ("POST", "/api/auth/login"): "public",
    ("POST", "/api/auth/accept"): "public",
    ("GET", "/api/auth/me"): "signed_in",
    ("POST", "/api/auth/logout"): "signed_in",
    ("POST", "/api/auth/switch"): "signed_in",  # membership checked in the route
    ("GET", "/api/users"): "platform:admin",
    ("POST", "/api/users"): "platform:admin",
    ("PUT", "/api/users/{user_id}"): "platform:admin",
    ("POST", "/api/users/{user_id}/link"): "platform:admin",
    ("GET", "/api/users/{user_id}/keys"): "platform:admin",
    ("GET", "/api/audit"): "tenant:manage",
    ("GET", "/api/teams"): "signed_in",  # returns readable teams only
    ("POST", "/api/teams"): "platform:admin",
    ("GET", "/api/teams/{tenant_id}"): "team:read",
    ("PUT", "/api/teams/{tenant_id}"): "team:read",  # each field checked in the route
    ("GET", "/api/teams/{tenant_id}/members"): "team:read",
    ("PUT", "/api/teams/{tenant_id}/members"): "team:manage",
    ("DELETE", "/api/teams/{tenant_id}/members/{user_id}"): "team:manage",
    ("GET", "/api/teams/{tenant_id}/keys"): "team:read",
    ("POST", "/api/teams/{tenant_id}/keys"): "team:write",
    ("DELETE", "/api/teams/{tenant_id}/keys/{key_id}"): "team:delete",
    ("GET", "/api/teams/{tenant_id}/budget"): "team:read",
    ("POST", "/api/teams/{tenant_id}/budget/reset"): "team:admin",
    ("GET", "/api/pricing"): "tenant:read",
    ("PUT", "/api/pricing/{model}"): "platform:admin",
    ("GET", "/api/prompts"): "tenant:read",
    ("POST", "/api/prompts"): "tenant:write",
    ("GET", "/api/prompts/{prompt_id}"): "tenant:read",
    ("PUT", "/api/prompts/{prompt_id}"): "tenant:write",
    ("GET", "/api/prompts/{prompt_id}/versions"): "tenant:read",
    ("GET", "/api/prompts/{prompt_id}/versions/{version}"): "tenant:read",
    ("POST", "/api/prompts/{prompt_id}/promote"): "tenant:write",
    ("POST", "/api/prompts/{prompt_id}/render"): "tenant:read",
    ("GET", "/api/datasets"): "tenant:read",
    ("POST", "/api/datasets"): "tenant:write",
    ("GET", "/api/datasets/{dataset_id}"): "tenant:read",
    ("GET", "/api/eval-runs"): "tenant:read",
    ("POST", "/api/eval-runs"): "tenant:write",
    ("GET", "/api/eval-runs/{run_id}"): "tenant:read",
    ("GET", "/api/eval-runs/{run_id}/summary"): "tenant:read",
    ("GET", "/api/dashboard/stats"): "tenant:read",
    ("GET", "/api/dashboard/analytics"): "tenant:read",
    ("GET", "/api/dashboard/traces"): "tenant:read",  # ?tenant_id= checked in the route
    ("GET", "/api/refunds"): "tenant:read",
    ("POST", "/api/refunds/scan"): "platform:admin",
    ("GET", "/api/refunds/{tenant_id}"): "team:read",
    ("POST", "/api/refunds/{tenant_id}"): "team:admin",
    ("POST", "/api/eval/team"): "test_hooks",
    ("GET", "/api/eval/providers"): "test_hooks",
    ("POST", "/api/playground/completions"): "tenant:read",
    ("POST", "/api/agent/chat"): "public",
    ("GET", "/api/teams/{tenant_id}/experiments"): "team:read",
    ("POST", "/api/teams/{tenant_id}/experiments"): "team:manage",
    ("GET", "/api/teams/{tenant_id}/experiments/{experiment_id}"): "team:read",
    ("PATCH", "/api/teams/{tenant_id}/experiments/{experiment_id}"): "team:manage",
    ("GET", "/api/teams/{tenant_id}/experiments/{experiment_id}/metrics"): "team:read",
}


def _api_routes():
    for router in (v for v in vars(main).values() if isinstance(v, APIRouter)):
        for route in router.routes:
            for method in route.methods:
                yield method, route


def _declared(route):
    """The access label nearest to the route, ignoring what it depends on itself."""
    labels = [d.call.access for d in route.dependant.dependencies if hasattr(d.call, "access")]
    return labels[0] if labels else "public"


def test_every_route_has_the_documented_access():
    assert {(method, route.path): _declared(route) for method, route in _api_routes()} == ACCESS


def test_the_table_covers_everything_the_app_serves():
    served = {
        (method.upper(), path) for path, methods in app.openapi()["paths"].items() for method in methods
        if path != "/health"
    }
    assert served == set(ACCESS)


@pytest.mark.parametrize("method,path", [k for k, v in ACCESS.items() if v not in ("public", "test_hooks")])
def test_signed_out_is_refused(client, method, path):
    assert current_session not in app.dependency_overrides
    assert client.request(method, path, json={}).status_code == 401
