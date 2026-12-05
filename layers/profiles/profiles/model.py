from dataclasses import dataclass
from typing import Any, Mapping, Optional


@dataclass(frozen=True)
class Profile:
    """A user's profile, keyed by the OIDC `sub` of their account."""

    sub: str
    mc_uuid: Optional[str]
    mc_username: Optional[str]
    whitelisted: bool
    linked_at: Optional[str]

    @classmethod
    def from_item(cls, item: Mapping[str, Any]) -> "Profile":
        return cls(
            sub=item["sub"],
            mc_uuid=item.get("mcUuid"),
            mc_username=item.get("mcUsername"),
            # Only a real DynamoDB BOOL true counts. A string "true" (an easy
            # mistake when entering items by hand) is treated as false.
            whitelisted=item.get("whitelisted") is True,
            linked_at=item.get("linkedAt"),
        )
