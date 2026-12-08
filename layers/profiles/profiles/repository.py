import os
from typing import Optional

import boto3
from botocore.exceptions import ClientError

from .errors import McAccountAlreadyLinked, ProfileAlreadyExists
from .model import Profile

# Each linked Minecraft account has a lock item in the profiles table, keyed
# by this prefix plus the account's UUID, holding only the owning `sub`.
# Because DynamoDB only enforces uniqueness on primary keys, this item is
# what guarantees an mcUuid is linked to at most one CB user. The prefix is
# known only to this module.
_MC_LOCK_PREFIX = "MCUUID#"


def is_lock_key(key: Optional[str]) -> bool:
    """Whether a table key belongs to an mcUuid lock item rather than a profile."""
    return bool(key) and key.startswith(_MC_LOCK_PREFIX)


def mc_lock_key(mc_uuid: str) -> str:
    return f"{_MC_LOCK_PREFIX}{mc_uuid}"


class ProfileRepository:
    """All reads and writes to the profiles table go through here."""

    def __init__(self, table_name: Optional[str] = None, table=None):
        if table is None:
            table_name = table_name or os.environ["PROFILES_TABLE"]
            table = boto3.resource("dynamodb").Table(table_name)
        self._table = table

    def get(self, sub: str) -> Optional[Profile]:
        if is_lock_key(sub):
            return None
        # Strongly consistent so a revoked user loses access immediately.
        response = self._table.get_item(Key={"sub": sub}, ConsistentRead=True)
        item = response.get("Item")
        return Profile.from_item(item) if item else None

    def create(self, profile: Profile) -> None:
        """Write a new profile and its mcUuid lock item in one transaction.

        Raises ProfileAlreadyExists if the sub already has a profile, or
        McAccountAlreadyLinked if the mcUuid is linked to another user. If
        both are true, ProfileAlreadyExists wins. Nothing is written unless
        both conditions pass.
        """
        if is_lock_key(profile.sub):
            raise ValueError("A profile's sub can't use the lock key prefix.")
        if not profile.mc_uuid:
            raise ValueError("A linked profile needs an mcUuid.")

        # The resource's client accepts plain Python values, like the Table.
        client = self._table.meta.client
        table_name = self._table.name
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": table_name,
                            "Item": profile.to_item(),
                            "ConditionExpression": "attribute_not_exists(#sub)",
                            "ExpressionAttributeNames": {"#sub": "sub"},
                        }
                    },
                    {
                        "Put": {
                            "TableName": table_name,
                            "Item": {"sub": mc_lock_key(profile.mc_uuid), "ownerSub": profile.sub},
                            "ConditionExpression": "attribute_not_exists(#sub)",
                            "ExpressionAttributeNames": {"#sub": "sub"},
                        }
                    },
                ]
            )
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            # One reason per transaction item, in order: [profile, lock].
            codes = [reason.get("Code") for reason in e.response.get("CancellationReasons", [])]
            if len(codes) >= 1 and codes[0] == "ConditionalCheckFailed":
                raise ProfileAlreadyExists() from e
            if len(codes) >= 2 and codes[1] == "ConditionalCheckFailed":
                raise McAccountAlreadyLinked() from e
            raise
