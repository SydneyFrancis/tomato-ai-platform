"""
Refund agent.

Scans the trace.events stream for failed requests (provider errors, timeouts)
where tokens may have been settled, and issues refunds by decrementing the
team's budget. Maintains a processed set so events are never refunded twice.

Refund policy:
  - Status 502 (all_providers_failed): full refund of any settled tokens
  - Status 500 (internal error): full refund
  - Any other status, 429 included: no refund
  - Status 200 with error in response: no refund (successful delivery)
  - Gateway-level rejections (401, 403, 429 budget): no settlement happened, no refund needed
"""

from __future__ import annotations

import json
import secrets
import time

import redis.asyncio as aioredis

from .redis_keys import TRACE_STREAM, key, parse_trace
from .stores import TeamStore

REFUNDABLE_STATUSES = {500, 502}


class RefundAgent:
    def __init__(self, redis: aioredis.Redis, teams: TeamStore):
        self.r = redis
        self._teams = teams

    async def scan_and_refund(self, tenant_id: int, count: int = 200) -> list[dict]:
        """Scan one tenant's recent traces for refundable errors and issue refunds."""
        processed = key("refund.processed", tenant_id)
        raw = await self.r.xrevrange(key(TRACE_STREAM, tenant_id), count=count)
        refunds = []

        for entry_id, fields in raw:
            if await self.r.sismember(processed, entry_id):
                continue

            ev = parse_trace(fields)
            if ev is None:
                continue

            status = ev.get("status", 0)
            tokens = (ev.get("prompt_tokens") or 0) + (ev.get("completion_tokens") or 0)
            if status in REFUNDABLE_STATUSES and tokens > 0:
                refunds.append(await self._issue_refund(
                    tenant_id, entry_id, ev.get("request_id", ""), tokens, f"provider_error_status_{status}",
                ))
            await self.r.sadd(processed, entry_id)

        return refunds

    async def failed_requests(self, tenant_id: int, count: int) -> list[dict]:
        """The refundable errors among one tenant's newest traces."""
        raw = await self.r.xrevrange(key(TRACE_STREAM, tenant_id), count=count)
        return [{
            "trace_id": entry_id,
            "request_id": ev.get("request_id", ""),
            "status": ev["status"],
            "error_code": ev.get("error_code", ""),
            "prompt_tokens": ev.get("prompt_tokens", 0),
            "completion_tokens": ev.get("completion_tokens", 0),
            "latency_ms": ev.get("latency_ms", 0),
        } for entry_id, fields in raw if (ev := parse_trace(fields)) and ev.get("status") in REFUNDABLE_STATUSES]

    async def _issue_refund(self, tenant_id: int, trace_id: str, request_id: str,
                            tokens: int, reason: str) -> dict:
        """Add the refund to the ledger and take the tokens off the budget."""
        await self._teams.record_usage(tenant_id, "refund", f"{trace_id}-{secrets.token_hex(4)}", tokens=tokens, reason=reason)
        bud_key = key("bud", tenant_id)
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
        await self.r.lpush(key("refund.log", tenant_id), json.dumps(refund))
        return refund

    async def manual_refund(self, tenant_id: int, tokens: int, reason: str = "manual") -> dict:
        """Issue a manual refund for a team."""
        return await self._issue_refund(tenant_id, "manual", "manual", tokens, reason)

    async def list_refunds(self, tenant_ids: list[int], count: int = 50) -> list[dict]:
        """Newest refunds across the given tenants."""
        entries = [
            json.loads(entry) for tid in tenant_ids
            for entry in await self.r.lrange(key("refund.log", tid), 0, count - 1)
        ]
        return sorted(entries, key=lambda e: e["ts"], reverse=True)[:count]
