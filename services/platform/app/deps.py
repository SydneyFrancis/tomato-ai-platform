"""Singleton factory and FastAPI dependency functions for app-wide services."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypeVar

from fastapi import HTTPException, Request

from .config import Settings
from .store import Store
from .user_store import UserStore
from .refund_agent import RefundAgent

T = TypeVar("T")


@dataclass(frozen=True)
class Services:
    """Holds the singleton instances created once at startup.

    Use ``Services.create()`` as the factory; the result is stored on
    ``app.state.services`` and exposed to route handlers through the
    ``get_*`` dependency functions below.
    """

    settings: Settings
    store: Store
    users: UserStore
    refund_agent: RefundAgent

    @classmethod
    def create(cls, settings: Settings, session_factory, rdb) -> Services:
        store = Store(session_factory, rdb)
        return cls(
            settings=settings,
            store=store,
            users=UserStore(session_factory, rdb),
            refund_agent=RefundAgent(rdb, store),
        )


def get_store(request: Request) -> Store:
    return request.app.state.services.store


def get_users(request: Request) -> UserStore:
    return request.app.state.services.users


def get_settings(request: Request) -> Settings:
    return request.app.state.services.settings


def get_refund_agent(request: Request) -> RefundAgent:
    return request.app.state.services.refund_agent


def or_404(found: T | None, detail: str) -> T:
    """What was looked up, or a 404 when there is nothing."""
    if not found:
        raise HTTPException(404, detail)
    return found
