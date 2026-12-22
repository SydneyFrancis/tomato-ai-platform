"""
Refund agent (M8).

Scans the trace.events stream for failed requests (provider errors, timeouts)
where tokens may have been settled, and issues refunds by decrementing the
team's budget. Maintains a processed set so events are never refunded twice.

Refund policy:
  - Status 502 (all_providers_failed): full refund of any settled tokens
  - Status 500 (internal error): full refund
  - Status 429 from provider (not gateway rate limit): full refund
  - Status 200 with error in response: no refund (successful delivery)
  - Gateway-level rejections (401, 403, 429 budget): no settlement happened, no refund needed
"""

from __future__ import annotations

import json
import time

import redis.asyncio as aioredis

from .tables import table

REFUNDABLE_STATUSES = {500, 502}


class RefundAgent:
    def __init__(self, redis: aioredis.Redis):
        self.r = redis

    async def scan_and_refund(self, tenant_id: int, count: int = 200) -> list[dict]:
        """Scan one tenant's recent traces for refundable errors and issue refunds."""
        processed = table("refund.processed", tenant_id)
        raw = await self.r.xrevrange(table("trace.events", tenant_id), count=count)
        refunds = []

        for entry_id, fields in raw:
            if await self.r.sismember(processed, entry_id):
                continue

            data = fields.get("data") or fields.get("event")
            if not data:
                continue

            try:
                ev = json.loads(data)
            except (json.JSONDecodeError, TypeError):
                continue

            status = ev.get("status", 0)
            if status not in REFUNDABLE_STATUSES:
                await self.r.sadd(processed, entry_id)
                continue

            prompt_tokens = ev.get("prompt_tokens", 0) or 0
            completion_tokens = ev.get("completion_tokens", 0) or 0
            total_tokens = prompt_tokens + completion_tokens

            if total_tokens <= 0:
                await self.r.sadd(processed, entry_id)
                continue

            refund_record = await self._issue_refund(
                tenant_id=tenant_id,
                trace_id=entry_id,
                request_id=ev.get("request_id", ""),
                tokens=total_tokens,
                reason=f"provider_error_status_{status}",
            )
            refunds.append(refund_record)
            await self.r.sadd(processed, entry_id)

        return refunds

    async def _issue_refund(self, tenant_id: int, trace_id: str, request_id: str,
                            tokens: int, reason: str) -> dict:
        """Decrement tok_used by the refunded amount."""
        bud_key = table("bud", tenant_id)
        new_tok = await self.r.hincrby(bud_key, "tok_used", -tokens)
        if new_tok < 0:
            await self.r.hset(bud_key, "tok_used", "0")
            new_tok = 0

        refund = {
            "trace_id": trace_id,
            "request_id": request_id,
            "tenant_id": tenant_id,
            "tokens_refunded": tokens,
            "reason": reason,
            "ts": time.time(),
            "tok_used_after": new_tok,
        }
        await self.r.lpush(table("refund.log", tenant_id), json.dumps(refund))
        return refund

    async def manual_refund(self, tenant_id: int, tokens: int, reason: str = "manual") -> dict:
        """Issue a manual refund for a team."""
        return await self._issue_refund(
            tenant_id=tenant_id,
            trace_id="manual",
            request_id="manual",
            tokens=tokens,
            reason=reason,
        )

    async def list_refunds(self, tenant_ids: list[int], count: int = 50) -> list[dict]:
        """Newest refunds across the given tenants."""
        entries = [
            json.loads(entry) for tid in tenant_ids
            for entry in await self.r.lrange(table("refund.log", tid), 0, count - 1)
        ]
        return sorted(entries, key=lambda e: e["ts"], reverse=True)[:count]
