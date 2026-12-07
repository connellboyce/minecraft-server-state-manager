from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional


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

    def to_item(self) -> Dict[str, Any]:
        """The DynamoDB item for this profile. Unset optional fields are left out."""
        item = {
            "sub": self.sub,
            "mcUuid": self.mc_uuid,
            "mcUsername": self.mc_username,
            "whitelisted": self.whitelisted,
            "linkedAt": self.linked_at,
        }
        return {key: value for key, value in item.items() if value is not None}

    def to_dict(self) -> Dict[str, Any]:
        """The API representation of this profile. Every field is always present."""
        return {
            "sub": self.sub,
            "mcUuid": self.mc_uuid,
            "mcUsername": self.mc_username,
            "whitelisted": self.whitelisted,
            "linkedAt": self.linked_at,
        }
