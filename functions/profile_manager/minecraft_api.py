"""Looks up a Minecraft account's profile with its access token.

The token is a login_with_xbox Minecraft services access token. Mojang
doesn't publish a key to verify it locally, so the profile call itself is
the validation: a 200 means the token is genuine, unexpired, and belongs to
an account that owns Minecraft: Java Edition.
"""
import json
import re
import urllib.error
import urllib.request

PROFILE_URL = "https://api.minecraftservices.com/minecraft/profile"

_TIMEOUT_SECONDS = 4
_UNDASHED_UUID = re.compile(r"^[0-9a-fA-F]{32}$")


class MinecraftApiError(Exception):
    """The profile lookup failed. `reason` says how the caller should respond."""

    INVALID_TOKEN = "invalid_token"  # Mojang rejected the token (401)
    NO_PROFILE = "no_profile"  # the account doesn't own Java Edition (404)
    RATE_LIMITED = "rate_limited"  # Mojang is throttling us (429)
    UPSTREAM = "upstream"  # anything else: errors, timeouts, bad responses

    def __init__(self, reason, detail):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def to_dashed_uuid(undashed):
    """Mojang's 32-hex-digit id as a dashed, lowercase UUID."""
    h = undashed.lower()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def fetch_profile(access_token):
    """Return (mc_uuid, mc_username) for the account that owns this token.

    The UUID is dashed and lowercase. Raises MinecraftApiError on any failure.
    """
    request = urllib.request.Request(
        PROFILE_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "profile-linker/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        reasons = {
            401: MinecraftApiError.INVALID_TOKEN,
            404: MinecraftApiError.NO_PROFILE,
            429: MinecraftApiError.RATE_LIMITED,
        }
        raise MinecraftApiError(reasons.get(e.code, MinecraftApiError.UPSTREAM), f"HTTP {e.code}") from e
    except Exception as e:
        raise MinecraftApiError(MinecraftApiError.UPSTREAM, f"{type(e).__name__}: {e}") from e

    mc_id = body.get("id") if isinstance(body, dict) else None
    mc_name = body.get("name") if isinstance(body, dict) else None
    if not isinstance(mc_id, str) or not _UNDASHED_UUID.match(mc_id) or not isinstance(mc_name, str) or not mc_name:
        raise MinecraftApiError(MinecraftApiError.UPSTREAM, "unexpected profile response")

    return to_dashed_uuid(mc_id), mc_name
