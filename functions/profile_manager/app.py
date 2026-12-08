"""Profile linking API.

POST /api/v2/profile links the caller's CB account (the `sub` of the CB
token, already validated by the API Gateway JWT authorizer) to the Minecraft
account behind the X-Minecraft-Token header. GET /api/v2/profile returns the
caller's profile.

Neither route checks the whitelist: a new profile is created with
whitelisted = false, and access to the server is granted separately.
"""
import json
import logging
from datetime import datetime, timezone

import discord_alerts
from profiles import McAccountAlreadyLinked, Profile, ProfileAlreadyExists, ProfileRepository

import minecraft_api
from minecraft_api import MinecraftApiError

MINECRAFT_TOKEN_HEADER = "x-minecraft-token"  # HTTP API lowercases header names

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_repository = None


def _profiles():
    # Created on first use and reused across warm invocations.
    global _repository
    if _repository is None:
        _repository = ProfileRepository()
    return _repository


def _log(event_name, **fields):
    logger.info(json.dumps({"event": event_name, **fields}, default=str))


def _response(status_code, body_dict):
    _log("response", statusCode=status_code, body=body_dict)
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body_dict),
    }


def lambda_handler(event, context):
    request_context = event.get("requestContext", {})
    http_context = request_context.get("http", {})
    method = http_context.get("method")

    # Never log the request's headers or body: both tokens travel in headers.
    _log(
        "invocation",
        trigger="http",
        method=method,
        path=event.get("rawPath"),
        sourceIp=http_context.get("sourceIp"),
        apiRequestId=request_context.get("requestId"),
        lambdaRequestId=context.aws_request_id,
    )

    claims = request_context.get("authorizer", {}).get("jwt", {}).get("claims", {})
    sub = claims.get("sub")
    if not sub:
        return _response(401, {"error": "Token has no subject."})

    if method == "GET":
        return get_profile(sub)

    if method == "POST":
        return link_profile(event, sub, claims)

    return _response(400, {"error": "Unsupported method."})


def get_profile(sub):
    profile = _profiles().get(sub)
    if profile is None:
        return _response(404, {"error": "You don't have a linked profile."})
    return _response(200, profile.to_dict())


def link_profile(event, sub, claims):
    headers = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
    minecraft_token = (headers.get(MINECRAFT_TOKEN_HEADER) or "").strip()
    if not minecraft_token:
        return _response(400, {"error": "The X-Minecraft-Token header is required."})

    try:
        mc_uuid, mc_username = minecraft_api.fetch_profile(minecraft_token)
    except MinecraftApiError as e:
        _log("minecraft_profile_failed", sub=sub, reason=e.reason, detail=e.detail)
        if e.reason == MinecraftApiError.INVALID_TOKEN:
            return _response(401, {"error": "Minecraft token is invalid or expired."})
        if e.reason == MinecraftApiError.NO_PROFILE:
            return _response(403, {"error": "This Microsoft account doesn't own Minecraft: Java Edition."})
        if e.reason == MinecraftApiError.RATE_LIMITED:
            return _response(503, {"error": "Minecraft services are rate limiting requests. Try again shortly."})
        return _response(502, {"error": "Couldn't reach Minecraft services. Try again shortly."})

    profile = Profile(
        sub=sub,
        mc_uuid=mc_uuid,
        mc_username=mc_username,
        whitelisted=False,
        linked_at=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )

    try:
        _profiles().create(profile)
    except ProfileAlreadyExists:
        _log("link_conflict", sub=sub, mcUuid=mc_uuid, reason="profile_exists")
        return _response(409, {"error": "You already have a linked profile."})
    except McAccountAlreadyLinked:
        _log("link_conflict", sub=sub, mcUuid=mc_uuid, reason="mc_account_linked")
        return _response(409, {"error": "This Minecraft account is already linked to another user."})

    _log("profile_linked", sub=sub, mcUuid=mc_uuid, mcUsername=mc_username)
    discord_alerts.notify_profile_linked(mc_username, mc_uuid, claims.get("username") or sub)

    return _response(201, profile.to_dict())
