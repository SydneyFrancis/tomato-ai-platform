"""Sample customer orders, for the refund resolution agent."""

from __future__ import annotations

from sqlalchemy import select

from ..models import MockOrder
from .base import SqlStore


def _order_dict(order: MockOrder) -> dict:
    return {
        "order_id": order.order_id, "customer": order.customer,
        "product": order.product, "amount_inr": order.amount_inr,
        "status": order.status, "ordered_at": order.ordered_at.isoformat(),
    }


class OrderStore(SqlStore):
    async def get_order(self, tenant_id: int, order_id: str) -> dict | None:
        async with self.Session(tenant_id) as session:
            order = (await session.execute(
                select(MockOrder).where(MockOrder.tenant_id == tenant_id, MockOrder.order_id == order_id),
            )).scalar_one_or_none()
        return _order_dict(order) if order else None

    async def list_orders(self, tenant_id: int, status: str | None = None, limit: int = 20) -> list[dict]:
        query = select(MockOrder).where(MockOrder.tenant_id == tenant_id)
        if status:
            query = query.where(MockOrder.status == status)
        async with self.Session(tenant_id) as session:
            result = await session.execute(query.order_by(MockOrder.ordered_at.desc()).limit(limit))
            return [_order_dict(o) for o in result.scalars()]
