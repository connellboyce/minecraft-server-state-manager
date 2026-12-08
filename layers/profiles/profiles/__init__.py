"""Shared access to the minecraft-server-profiles DynamoDB table.

Every function that touches the profiles table goes through this package:
- model: the Profile shape (the only place item attributes are named)
- repository: all DynamoDB access, including the mcUuid lock items that
  keep each Minecraft account linked to at most one CB user
- authz: the authorization policy built on top of the repository
- errors: the conflicts a new link can raise

Handlers should call `authorize(sub)` (which returns the caller's Profile,
or None if they aren't allowed) or `is_authorized(sub)`, rather than
checking a Profile's fields themselves, so the policy stays in one place.
New links go through `ProfileRepository.create`, never a direct write.
"""
from .authz import authorize, is_authorized
from .errors import McAccountAlreadyLinked, ProfileAlreadyExists, ProfileLinkConflict
from .model import Profile
from .repository import ProfileRepository

__all__ = [
    "McAccountAlreadyLinked",
    "Profile",
    "ProfileAlreadyExists",
    "ProfileLinkConflict",
    "ProfileRepository",
    "authorize",
    "is_authorized",
]
