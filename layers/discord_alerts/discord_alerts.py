"""Posts alerts to a Discord webhook as embeds: server start/stop, and newly
linked profiles waiting to be whitelisted.

Shared by every function through the discord_alerts layer. The webhook URL is
a secret, stored as an SSM SecureString whose name is in
DISCORD_WEBHOOK_PARAM. Alerts are best-effort: any failure is logged and
swallowed so a Discord problem can never fail the request that triggered it.
"""
import json
import logging
import os
import urllib.request
from datetime import datetime, timezone

import boto3

EMBED_COLOR = 0x417505
TITLE_STARTED = "Your Minecraft Server is up!"
TITLE_STOPPED = "Your Minecraft Server is sleeping!"
TITLE_PROFILE_LINKED = "New player waiting to be whitelisted!"
AUTOMATION_ACTOR = "AWS EventBridge"

_TIMEOUT_SECONDS = 3

logger = logging.getLogger()
_ssm = boto3.client("ssm")
_webhook_url_cache = None


def _log(event_name, **fields):
    logger.info(json.dumps({"event": event_name, **fields}, default=str))


def _webhook_url():
    global _webhook_url_cache
    if _webhook_url_cache is None:
        response = _ssm.get_parameter(Name=os.environ["DISCORD_WEBHOOK_PARAM"], WithDecryption=True)
        _webhook_url_cache = response["Parameter"]["Value"]
    return _webhook_url_cache


def format_duration(seconds):
    hours, remainder = divmod(max(int(seconds), 0), 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}h {minutes}m {secs}s"


def build_embed(title, actor, uptime_seconds=None, now=None):
    now = now or datetime.now(timezone.utc)
    description = f"**State change made by:**\n{actor}"
    if uptime_seconds is not None:
        description += f"\n\n**Uptime**\n{format_duration(uptime_seconds)}"
    return {
        "title": title,
        "description": description,
        "color": EMBED_COLOR,
        "timestamp": now.isoformat(),
    }


def notify_started(actor):
    _send(build_embed(TITLE_STARTED, actor))


def notify_stopped(actor, uptime_seconds):
    _send(build_embed(TITLE_STOPPED, actor, uptime_seconds))


def build_profile_linked_embed(mc_username, mc_uuid, cb_user, now=None):
    now = now or datetime.now(timezone.utc)
    description = (
        f"**Minecraft username:**\n{mc_username}"
        f"\n\n**Minecraft UUID:**\n{mc_uuid}"
        f"\n\n**Linked by:**\n{cb_user}"
    )
    return {
        "title": TITLE_PROFILE_LINKED,
        "description": description,
        "color": EMBED_COLOR,
        "timestamp": now.isoformat(),
    }


def notify_profile_linked(mc_username, mc_uuid, cb_user):
    _send(build_profile_linked_embed(mc_username, mc_uuid, cb_user))


def _send(embed):
    try:
        request = urllib.request.Request(
            _webhook_url(),
            data=json.dumps({"embeds": [embed]}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                # Discord rejects urllib's default User-Agent.
                "User-Agent": "server-alerts/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            _log("discord_alert_sent", title=embed["title"], statusCode=response.status)
    except Exception as e:
        _log("discord_alert_failed", title=embed["title"], error=f"{type(e).__name__}: {e}")
