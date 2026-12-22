from fastapi import APIRouter, Depends, Query

from ..auth import require_admin

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/stats")
async def stats(_=Depends(require_admin)):
    from ..main import store
    return await store.dashboard_stats()


@router.get("/traces")
async def traces(
    count: int = Query(50, ge=1, le=500),
    team_id: str | None = None,
    _=Depends(require_admin),
):
    from ..main import store
    return await store.read_traces(count=count, team_id=team_id)


@router.get("/analytics")
async def analytics(
    window: int = Query(3600, ge=60, le=86400),
    _=Depends(require_admin),
):
    from ..main import store
    return await store.dashboard_analytics(window_seconds=window)
