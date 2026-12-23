"""Singleton factory and FastAPI dependency functions for app-wide services."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from .config import Settings
from .pg_store import Store
from .pg_user_store import UserStore
from .refund_agent import RefundAgent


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
    def create(
        cls,
        settings: Settings,
        session_factory,
        rdb,
    ) -> Services:
        return cls(
            settings=settings,
            store=Store(session_factory, rdb),
            users=UserStore(session_factory, rdb),
            refund_agent=RefundAgent(rdb),
        )


def get_services(request: Request) -> Services:
    return request.app.state.services


def get_store(request: Request) -> Store:
    return request.app.state.services.store


def get_users(request: Request) -> UserStore:
    return request.app.state.services.users


def get_settings(request: Request) -> Settings:
    return request.app.state.services.settings


def get_refund_agent(request: Request) -> RefundAgent:
    return request.app.state.services.refund_agent
