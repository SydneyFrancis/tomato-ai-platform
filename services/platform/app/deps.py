"""The app's services: made once at startup, and handed to the routes that ask for them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypeVar

import redis.asyncio as aioredis
from fastapi import HTTPException, Request

from .config import Settings
from .database import TenantSessions
from .refund_agent import RefundAgent
from .stores import (
    DashboardStore, EvalStore, ExperimentStore, KeyStore, MetaStore, OrderStore, PriceStore, PromptStore, TeamStore,
    UserStore,
)

T = TypeVar("T")


@dataclass(frozen=True)
class Services:
    settings: Settings
    teams: TeamStore
    keys: KeyStore
    prices: PriceStore
    prompts: PromptStore
    evals: EvalStore
    experiments: ExperimentStore
    orders: OrderStore
    dashboard: DashboardStore
    users: UserStore
    meta: MetaStore
    refund_agent: RefundAgent

    @classmethod
    def create(cls, settings: Settings, sessions: TenantSessions, rdb: aioredis.Redis) -> Services:
        teams = TeamStore(sessions, rdb)
        return cls(
            settings=settings, teams=teams, keys=KeyStore(sessions, rdb), prices=PriceStore(sessions, rdb),
            prompts=PromptStore(sessions), evals=EvalStore(sessions), experiments=ExperimentStore(sessions),
            orders=OrderStore(sessions), dashboard=DashboardStore(rdb, teams), users=UserStore(sessions, rdb),
            meta=MetaStore(sessions), refund_agent=RefundAgent(rdb, teams),
        )

    async def sync_to_redis(self) -> None:
        """Give the gateway its copy of everything it needs to admit and charge requests."""
        for store in (self.teams, self.keys, self.prices):
            await store.sync()


def get_services(request: Request) -> Services:
    return request.app.state.services


def get_settings(request: Request) -> Settings:
    return get_services(request).settings


def get_teams(request: Request) -> TeamStore:
    return get_services(request).teams


def get_keys(request: Request) -> KeyStore:
    return get_services(request).keys


def get_prices(request: Request) -> PriceStore:
    return get_services(request).prices


def get_prompts(request: Request) -> PromptStore:
    return get_services(request).prompts


def get_evals(request: Request) -> EvalStore:
    return get_services(request).evals


def get_experiments(request: Request) -> ExperimentStore:
    return get_services(request).experiments


def get_dashboard(request: Request) -> DashboardStore:
    return get_services(request).dashboard


def get_users(request: Request) -> UserStore:
    return get_services(request).users


def get_refund_agent(request: Request) -> RefundAgent:
    return get_services(request).refund_agent


def or_404(found: T | None, detail: str) -> T:
    """What was looked up, or a 404 when there is nothing."""
    if not found:
        raise HTTPException(404, detail)
    return found
