from typing import Optional

from .model import Profile
from .repository import ProfileRepository, is_lock_key

_default_repository: Optional[ProfileRepository] = None


def _repository() -> ProfileRepository:
    # Created on first use and reused across warm invocations.
    global _default_repository
    if _default_repository is None:
        _default_repository = ProfileRepository()
    return _default_repository


def authorize(sub: Optional[str], repository: Optional[ProfileRepository] = None) -> Optional[Profile]:
    """Return the caller's profile if they may manage the server, else None.

    Fails closed: no sub, a sub shaped like an mcUuid lock key, no profile,
    or a profile that isn't whitelisted all return None. DynamoDB errors are
    raised, not swallowed.
    """
    if not sub or is_lock_key(sub):
        return None
    profile = (repository or _repository()).get(sub)
    if profile is None or not profile.whitelisted:
        return None
    return profile


def is_authorized(sub: Optional[str], repository: Optional[ProfileRepository] = None) -> bool:
    """Whether the user with this OIDC `sub` may manage the server."""
    return authorize(sub, repository) is not None
