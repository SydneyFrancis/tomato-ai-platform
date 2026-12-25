"""Budget-threshold email alerts.

A background task reads the ``budget.alerts`` Redis stream (populated by
settle.lua when spend crosses 80 % or 100 % of a team's INR budget) and
sends an SMTP email to every *owner* of that team.
"""
from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage

import redis.asyncio as aioredis

from . import anomaly as anomaly_mod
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


def _build_email(
    *,
    to: str,
    from_addr: str,
    team_name: str,
    threshold: int,
    used: int,
    limit: int,
) -> EmailMessage:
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


def _send_smtp(settings: Settings, msg: EmailMessage) -> None:
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as srv:
        if settings.smtp_tls:
            srv.starttls()
        if settings.smtp_user:
            srv.login(settings.smtp_user, settings.smtp_password)
        srv.send_message(msg)


async def _process_alert(
    settings: Settings,
    users: UserStore,
    team_cache: dict[int, dict | None],
    *,
    tenant_id: int,
    threshold: int,
    used_micro: int,
    limit_micro: int,
) -> None:
    if not settings.smtp_host:
        log.info("alert: team %d hit %d%% but SMTP not configured", tenant_id, threshold)
        return

    members = await users.members(tenant_id)
    owners = [uid for uid, role in members.items() if role == OWNER_ROLE]
    if not owners:
        log.warning("alert: team %d has no owners to notify", tenant_id)
        return

    team_name = f"team-{tenant_id}"
    for uid in owners:
        user = await users.get(uid)
        if not user or not user.email:
            continue
        msg = _build_email(
            to=user.email,
            from_addr=settings.smtp_from,
            team_name=team_name,
            threshold=threshold,
            used=used_micro,
            limit=limit_micro,
        )
        try:
            await asyncio.to_thread(_send_smtp, settings, msg)
            log.info("alert: sent %d%% email to %s for team %d", threshold, user.email, tenant_id)
        except Exception:
            log.exception("alert: failed to send email to %s", user.email)


async def run_alert_worker(
    rdb: aioredis.Redis,
    settings: Settings,
    users: UserStore,
    *,
    shutdown: asyncio.Event,
) -> None:
    try:
        await rdb.xgroup_create(ALERT_STREAM, ALERT_CONSUMER_GROUP, id="0", mkstream=True)
    except aioredis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise

    team_cache: dict[int, dict | None] = {}
    log.info("alert worker started, listening on %s", ALERT_STREAM)

    while not shutdown.is_set():
        try:
            entries = await rdb.xreadgroup(
                ALERT_CONSUMER_GROUP, ALERT_CONSUMER_NAME,
                {ALERT_STREAM: ">"}, count=10, block=2000,
            )
        except asyncio.CancelledError:
            break
        except Exception:
            log.exception("alert worker: read error, backing off")
            await asyncio.sleep(5)
            continue

        if not entries:
            continue

        for stream_name, messages in entries:
            for msg_id, fields in messages:
                try:
                    tenant_id = int(fields.get("tenant_id", 0))
                    threshold = int(fields.get("threshold", 0))
                    used_micro = int(fields.get("used_micro", 0))
                    limit_micro = int(fields.get("limit_micro", 0))
                    await _process_alert(
                        settings, users, team_cache,
                        tenant_id=tenant_id, threshold=threshold,
                        used_micro=used_micro, limit_micro=limit_micro,
                    )
                except Exception:
                    log.exception("alert worker: failed processing %s", msg_id)
                await rdb.xack(ALERT_STREAM, ALERT_CONSUMER_GROUP, msg_id)

    log.info("alert worker stopped")


def _build_anomaly_email(
    *,
    to: str,
    from_addr: str,
    team_name: str,
    hour_spend: int,
    avg_hourly: int,
    ratio: str,
) -> EmailMessage:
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


async def _process_anomaly(
    settings: Settings,
    users: UserStore,
    *,
    tenant_id: int,
    hour_spend_micro: int,
    avg_hourly_micro: int,
    ratio: str,
) -> None:
    if not settings.smtp_host:
        log.info("anomaly: team %d spike %sx but SMTP not configured", tenant_id, ratio)
        return

    members = await users.members(tenant_id)
    owners = [uid for uid, role in members.items() if role == OWNER_ROLE]
    if not owners:
        return

    team_name = f"team-{tenant_id}"
    for uid in owners:
        user = await users.get(uid)
        if not user or not user.email:
            continue
        msg = _build_anomaly_email(
            to=user.email,
            from_addr=settings.smtp_from,
            team_name=team_name,
            hour_spend=hour_spend_micro,
            avg_hourly=avg_hourly_micro,
            ratio=ratio,
        )
        try:
            await asyncio.to_thread(_send_smtp, settings, msg)
            log.info("anomaly: sent spike email to %s for team %d", user.email, tenant_id)
        except Exception:
            log.exception("anomaly: failed to send email to %s", user.email)


async def run_anomaly_worker(
    rdb: aioredis.Redis,
    settings: Settings,
    users: UserStore,
    *,
    shutdown: asyncio.Event,
) -> None:
    try:
        await rdb.xgroup_create(ANOMALY_STREAM, ANOMALY_CONSUMER_GROUP, id="0", mkstream=True)
    except aioredis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise

    log.info("anomaly worker started, listening on %s", ANOMALY_STREAM)

    while not shutdown.is_set():
        try:
            entries = await rdb.xreadgroup(
                ANOMALY_CONSUMER_GROUP, ANOMALY_CONSUMER_NAME,
                {ANOMALY_STREAM: ">"}, count=10, block=2000,
            )
        except asyncio.CancelledError:
            break
        except Exception:
            log.exception("anomaly worker: read error, backing off")
            await asyncio.sleep(5)
            continue

        if not entries:
            continue

        for stream_name, messages in entries:
            for msg_id, fields in messages:
                try:
                    tenant_id = int(fields.get("tenant_id", 0))
                    hour_spend = int(fields.get("hour_spend_micro", 0))
                    avg_hourly = int(fields.get("avg_hourly_micro", 0))
                    ratio = fields.get("ratio", "0")
                    await _process_anomaly(
                        settings, users,
                        tenant_id=tenant_id,
                        hour_spend_micro=hour_spend,
                        avg_hourly_micro=avg_hourly,
                        ratio=ratio,
                    )
                except Exception:
                    log.exception("anomaly worker: failed processing %s", msg_id)
                await rdb.xack(ANOMALY_STREAM, ANOMALY_CONSUMER_GROUP, msg_id)

    log.info("anomaly worker stopped")
