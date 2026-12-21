from fastapi import Depends, HTTPException, Request


def require_admin(request: Request) -> str:
    from .main import settings

    if not settings.admin_token:
        return "anonymous"
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if token != settings.admin_token:
        raise HTTPException(status_code=401, detail="Invalid admin token")
    return token
