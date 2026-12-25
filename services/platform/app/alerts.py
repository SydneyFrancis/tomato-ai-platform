"""Budget-threshold email alerts.

A background task reads the ``budget.alerts`` Redis stream (populated by
settle.lua when spend crosses 80 % or 100 % of a team's INR budget) and
sends an SMTP email to every *owner* of that team.
"""
from __future__ import annotations

import asyncio
import logging
import smtplib
from collections.abc import Awaitable, Callable
from email.message import EmailMessage

import redis.asyncio as aioredis

from .anomaly import record_spend
from .config import (
    ALERT_CONSUMER_GROUP, ALERT_CONSUMER_NAME, ALERT_STREAM,
    ANOMALY_CONSUMER_GROUP, ANOMALY_CONSUMER_NAME, ANOMALY_STREAM,
    MICRO_INR, Settings,
)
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


async def _notify_owners(
    settings: Settings,
    users: UserStore,
    tenant_id: int,
    build_msg: Callable[[str, str, str], EmailMessage],
    label: str,
) -> None:
    if not settings.smtp_host:
        log.info("%s: team %d but SMTP not configured", label, tenant_id)
        return

    members = await users.members(tenant_id)
    owners = [uid for uid, role in members.items() if role == OWNER_ROLE]
    if not owners:
        log.warning("%s: team %d has no owners to notify", label, tenant_id)
        return

    team_name = f"team-{tenant_id}"
    for uid in owners:
        user = await users.get(uid)
        if not user or not user.email:
            continue
        msg = build_msg(user.email, settings.smtp_from, team_name)
        try:
            await asyncio.to_thread(_send_smtp, settings, msg)
            log.info("%s: sent email to %s for team %d", label, user.email, tenant_id)
        except Exception:
            log.exception("%s: failed to send email to %s", label, user.email)


def _build_budget_email(to: str, from_addr: str, team_name: str, *, threshold: int, used: int, limit: int) -> EmailMessage:
    pct = round(used / limit * 100, 1) if limit else 0
    subject = f"[Tomato] Budget alert: {team_name} reached {threshold}%"
    body = (
        f"Team \"{team_name}\" has used {_format_inr(used)} of its "
        f"{_format_inr(limit)} budget ({pct}%).\n\n"
        f"Threshold crossed: {threshold}%\n\n"
        "Review usage or raise the budget in the Tomato admin portal."
    )
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to
    msg.set_content(body)
    return msg


def _build_anomaly_email(to: str, from_addr: str, team_name: str, *, hour_spend: int, avg_hourly: int, ratio: str) -> EmailMessage:
    subject = f"[Tomato] Cost spike: {team_name} spending {ratio}x normal rate"
    body = (
        f"Team \"{team_name}\" spent {_format_inr(hour_spend)} in the last hour, "
        f"which is {ratio}x the rolling average of {_format_inr(avg_hourly)}/hr.\n\n"
        "This may indicate a runaway loop or unexpected traffic surge.\n\n"
        "Review usage in the Tomato admin portal."
    )
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to
    msg.set_content(body)
    return msg


async def _run_stream_worker(
    rdb: aioredis.Redis,
    stream: str,
    group: str,
    consumer: str,
    process: Callable[[dict], Awaitable[None]],
    *,
    shutdown: asyncio.Event,
    label: str,
) -> None:
    try:
        await rdb.xgroup_create(stream, group, id="0", mkstream=True)
    except aioredis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise

    log.info("%s started, listening on %s", label, stream)

    while not shutdown.is_set():
        try:
            entries = await rdb.xreadgroup(group, consumer, {stream: ">"}, count=10, block=2000)
        except asyncio.CancelledError:
            break
        except Exception:
            log.exception("%s: read error, backing off", label)
            await asyncio.sleep(5)
            continue

        if not entries:
            continue

        for _stream_name, messages in entries:
            for msg_id, fields in messages:
                try:
                    await process(fields)
                except Exception:
                    log.exception("%s: failed processing %s", label, msg_id)
                await rdb.xack(stream, group, msg_id)

    log.info("%s stopped", label)


async def run_alert_worker(
    rdb: aioredis.Redis,
    settings: Settings,
    users: UserStore,
    *,
    shutdown: asyncio.Event,
) -> None:
    last_seen: dict[int, int] = {}

    async def process(fields: dict) -> None:
        tenant_id = int(fields.get("tenant_id", 0))
        threshold = int(fields.get("threshold", 0))
        used_micro = int(fields.get("used_micro", 0))
        limit_micro = int(fields.get("limit_micro", 0))
        prev = last_seen.get(tenant_id, 0)
        incremental = max(0, used_micro - prev)
        last_seen[tenant_id] = used_micro
        if incremental > 0:
            await record_spend(rdb, tenant_id, incremental)
        await _notify_owners(
            settings, users, tenant_id,
            lambda to, fr, tn: _build_budget_email(to, fr, tn, threshold=threshold, used=used_micro, limit=limit_micro),
            f"alert({threshold}%)",
        )

    await _run_stream_worker(rdb, ALERT_STREAM, ALERT_CONSUMER_GROUP, ALERT_CONSUMER_NAME, process, shutdown=shutdown, label="alert worker")


async def run_anomaly_worker(
    rdb: aioredis.Redis,
    settings: Settings,
    users: UserStore,
    *,
    shutdown: asyncio.Event,
) -> None:
    async def process(fields: dict) -> None:
        tenant_id = int(fields.get("tenant_id", 0))
        hour_spend = int(fields.get("hour_spend_micro", 0))
        avg_hourly = int(fields.get("avg_hourly_micro", 0))
        ratio = fields.get("ratio", "0")
        await _notify_owners(
            settings, users, tenant_id,
            lambda to, fr, tn: _build_anomaly_email(to, fr, tn, hour_spend=hour_spend, avg_hourly=avg_hourly, ratio=ratio),
            f"anomaly({ratio}x)",
        )

    await _run_stream_worker(rdb, ANOMALY_STREAM, ANOMALY_CONSUMER_GROUP, ANOMALY_CONSUMER_NAME, process, shutdown=shutdown, label="anomaly worker")
