"""Shared access to the minecraft-server-profiles DynamoDB table.

Every function that touches the profiles table goes through this package:
- model: the Profile shape (the only place item attributes are named)
- repository: all DynamoDB access
- authz: the authorization policy built on top of the repository

Handlers should call `authorize(sub)` (which returns the caller's Profile,
or None if they aren't allowed) or `is_authorized(sub)`, rather than
checking a Profile's fields themselves, so the policy stays in one place.
"""
from .authz import authorize, is_authorized
from .model import Profile
from .repository import ProfileRepository

__all__ = ["Profile", "ProfileRepository", "authorize", "is_authorized"]
