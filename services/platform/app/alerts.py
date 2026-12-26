"""Email alerts to the owners of a team.

One background task reads ``budget.alerts``, where settle.lua reports spend
that crosses 80 % or 100 % of a team's INR budget. The other one reads
``budget.anomalies``, where anomaly.py reports cost spikes.
"""
from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage

import redis.asyncio as aioredis

from .config import ALERT_STREAM, ANOMALY_STREAM, MICRO_INR, Settings
from .streams import run_stream_worker
from .user_store import UserStore

log = logging.getLogger(__name__)

OWNER_ROLE = "owner"


def _format_inr(micro: int) -> str:
    return f"\u20b9{micro / MICRO_INR:,.2f}"


def _send_smtp(settings: Settings, msg: EmailMessage) -> None:
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as srv:
        if settings.smtp_tls:
            srv.starttls()
        if settings.smtp_user:
            srv.login(settings.smtp_user, settings.smtp_password)
        srv.send_message(msg)


def _email(from_addr: str, to: str, subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to
    msg.set_content(body)
    return msg


async def _notify_owners(
    settings: Settings, users: UserStore, tenant_id: int, *, label: str, subject: str, body: str,
) -> None:
    if not settings.smtp_host:
        log.info("%s: team %d but SMTP not configured", label, tenant_id)
        return

    owners = [uid for uid, role in (await users.members(tenant_id)).items() if role == OWNER_ROLE]
    if not owners:
        log.warning("%s: team %d has no owners to notify", label, tenant_id)
        return

    for user in (await users.get_many(owners)).values():
        try:
            await asyncio.to_thread(_send_smtp, settings, _email(settings.smtp_from, user.email, subject, body))
            log.info("%s: sent email to %s for team %d", label, user.email, tenant_id)
        except Exception:
            log.exception("%s: failed to send email to %s", label, user.email)


async def run_alert_worker(rdb: aioredis.Redis, settings: Settings, users: UserStore) -> None:
    async def process(fields: dict) -> None:
        tenant_id, threshold, used, limit = (
            int(fields.get(name, 0)) for name in ("tenant_id", "threshold", "used_micro", "limit_micro")
        )
        pct = round(used / limit * 100, 1) if limit else 0
        await _notify_owners(
            settings, users, tenant_id, label=f"alert({threshold}%)",
            subject=f"[Tomato] Budget alert: team-{tenant_id} reached {threshold}%",
            body=(
                f"Team \"team-{tenant_id}\" has used {_format_inr(used)} of its "
                f"{_format_inr(limit)} budget ({pct}%).\n\n"
                f"Threshold crossed: {threshold}%\n\n"
                "Review usage or raise the budget in the Tomato admin portal."
            ),
        )

    await run_stream_worker(rdb, ALERT_STREAM, process)


async def run_anomaly_worker(rdb: aioredis.Redis, settings: Settings, users: UserStore) -> None:
    async def process(fields: dict) -> None:
        tenant_id, hour_spend, avg_hourly = (
            int(fields.get(name, 0)) for name in ("tenant_id", "hour_spend_micro", "avg_hourly_micro")
        )
        ratio = fields.get("ratio", "0")
        await _notify_owners(
            settings, users, tenant_id, label=f"anomaly({ratio}x)",
            subject=f"[Tomato] Cost spike: team-{tenant_id} spending {ratio}x normal rate",
            body=(
                f"Team \"team-{tenant_id}\" spent {_format_inr(hour_spend)} in the last hour, "
                f"which is {ratio}x the rolling average of {_format_inr(avg_hourly)}/hr.\n\n"
                "This may indicate a runaway loop or unexpected traffic surge.\n\n"
                "Review usage in the Tomato admin portal."
            ),
        )

    await run_stream_worker(rdb, ANOMALY_STREAM, process)
