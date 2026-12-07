class ProfileLinkConflict(Exception):
    """Base class for a link that would break a one-to-one rule."""


class ProfileAlreadyExists(ProfileLinkConflict):
    """The CB user (`sub`) already has a profile."""


class McAccountAlreadyLinked(ProfileLinkConflict):
    """The Minecraft account (`mcUuid`) is already linked to another CB user."""
