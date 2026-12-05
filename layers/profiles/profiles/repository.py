import os
from typing import Optional

import boto3

from .model import Profile


class ProfileRepository:
    """All reads and writes to the profiles table go through here."""

    def __init__(self, table_name: Optional[str] = None, table=None):
        if table is None:
            table_name = table_name or os.environ["PROFILES_TABLE"]
            table = boto3.resource("dynamodb").Table(table_name)
        self._table = table

    def get(self, sub: str) -> Optional[Profile]:
        # Strongly consistent so a revoked user loses access immediately.
        response = self._table.get_item(Key={"sub": sub}, ConsistentRead=True)
        item = response.get("Item")
        return Profile.from_item(item) if item else None
