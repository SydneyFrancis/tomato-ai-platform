from fastapi import APIRouter, Depends, Query

from ..auth import check_team, require_tenant
from ..deps import get_store
from ..store import Store
from ..roles import READ, Session
from ..redis_keys import PLATFORM

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/stats")
async def stats(session: Session = Depends(require_tenant(READ)), store: Store = Depends(get_store)):
    return await store.dashboard_stats(session.tenant_id)


@router.get("/traces")
async def traces(
    count: int = Query(50, ge=1, le=500),
    tenant_id: int | None = Query(None, ge=PLATFORM),
    session: Session = Depends(require_tenant(READ)),
    store: Store = Depends(get_store),
):
    tenant_id = session.tenant_id if tenant_id is None else tenant_id
    check_team(session, READ, tenant_id)
    return await store.read_traces(tenant_id, count)


@router.get("/analytics")
async def analytics(
    window: int = Query(3600, ge=60, le=86400),
    session: Session = Depends(require_tenant(READ)),
    store: Store = Depends(get_store),
):
    return await store.dashboard_analytics(session.tenant_id, window_seconds=window)
