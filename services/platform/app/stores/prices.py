"""What a model costs, in micro-INR per 1000 tokens."""

from __future__ import annotations

from sqlalchemy import func, select

from ..models import ModelPrice
from ..redis_keys import PLATFORM
from .base import CachedStore

DEFAULT_MODEL = "__default__"  # the price of every model that has none of its own


def _price_dict(p: ModelPrice) -> dict:
    return {"model": p.model, "in_micro_per_1k": p.in_micro_per_1k, "out_micro_per_1k": p.out_micro_per_1k}


class PriceStore(CachedStore):
    async def set_pricing(self, model: str, in_micro_per_1k: int, out_micro_per_1k: int) -> dict:
        async with self.Session(PLATFORM) as session:
            price = await session.merge(ModelPrice(
                model=model, in_micro_per_1k=in_micro_per_1k, out_micro_per_1k=out_micro_per_1k, updated_at=func.now(),
            ))
            await session.commit()
        await self._cache_price(price)
        return _price_dict(price)

    async def list_pricing(self) -> list[dict]:
        async with self.Session(PLATFORM) as session:
            result = await session.execute(select(ModelPrice).order_by(ModelPrice.model))
            return [_price_dict(p) for p in result.scalars()]

    async def price_of(self, model: str) -> dict:
        """The model's own price, else the default one, as settle.lua charges it."""
        prices = {p["model"]: p for p in await self.list_pricing()}
        return prices.get(model) or prices.get(DEFAULT_MODEL) or {"in_micro_per_1k": 0, "out_micro_per_1k": 0}

    async def _cache_price(self, p: ModelPrice) -> None:
        await self.r.hset(f"price:{p.model}", mapping={
            "in_micro_per_1k": p.in_micro_per_1k, "out_micro_per_1k": p.out_micro_per_1k,
        })

    async def sync(self) -> None:
        async with self.Session(PLATFORM) as session:
            prices = (await session.execute(select(ModelPrice))).scalars().all()
        for p in prices:
            await self._cache_price(p)
