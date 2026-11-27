"""Firestore operations used by Home Assistant, based on the Baby Daybook SDK."""

from asyncio import gather
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from .auth import ApiError, AuthError, FirebaseAuth, request_json

PROJECT_DOCUMENTS = "projects/baby-daybook-app/databases/(default)/documents"
DOCUMENTS = f"https://firestore.googleapis.com/v1/{PROJECT_DOCUMENTS}"
CHANGE_LIMIT = 500
PAGE_SIZE = 300


@dataclass(frozen=True)
class Document:
    """A Firestore document with decoded fields and its write precondition."""

    uid: str
    fields: dict[str, Any]
    update_time: str | None


@dataclass(frozen=True)
class Baby:
    """One readable Baby Daybook profile."""

    uid: str
    name: str

    @property
    def path(self) -> str:
        return f"babyData/babyUid_{self.uid}"


def flag(value: Any) -> bool:
    """Read native flags written as either integers or booleans."""
    return value is True or type(value) is int and value == 1


def document(payload: dict) -> Document:
    """Decode a document's scalar fields used by the integration."""
    try:
        fields = {}
        for key, value in payload.get("fields", {}).items():
            kind, data = next(iter(value.items()))
            if kind == "integerValue":
                fields[key] = int(data)
            elif kind in (
                "stringValue",
                "booleanValue",
                "doubleValue",
                "timestampValue",
            ):
                fields[key] = data
        return Document(
            payload["name"].rsplit("/", 1)[-1], fields, payload.get("updateTime")
        )
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        raise ApiError from None


def encode(value: str | bool | int | float) -> dict:
    """Encode scalar values in the form used by the Android app."""
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int) or value.is_integer():
        return {"integerValue": str(int(value))}
    return {"doubleValue": value}


class DaybookApi:
    """Read and write records as the authenticated Firebase user."""

    def __init__(self, auth: FirebaseAuth) -> None:
        self.auth = auth

    async def _request(self, method: str, suffix: str, **kwargs: Any) -> Any:
        token = await self.auth.access_token()
        for attempt in range(2):
            try:
                return await request_json(
                    self.auth.http,
                    method,
                    f"{DOCUMENTS}{suffix}",
                    headers={"Authorization": f"Bearer {token}"},
                    **kwargs,
                )
            except ApiError as err:
                if err.status != 401:
                    raise
                if attempt:
                    raise AuthError(401) from None
                token = await self.auth.access_token(rejected=token)

    async def get(self, path: str, fields: tuple[str, ...] = ()) -> Document | None:
        """Fetch one document or return None when it has been removed."""
        try:
            return document(
                await self._request(
                    "GET",
                    f"/{quote(path, safe='/')}",
                    params=[("mask.fieldPaths", field) for field in fields],
                )
            )
        except ApiError as err:
            if err.status == 404:
                return None
            raise

    async def list_documents(self, path: str) -> list[Document]:
        """Read every page in a collection, including synchronization tombstones."""
        params = {"pageSize": str(PAGE_SIZE)}
        seen_tokens = set()
        documents = []
        while True:
            response = await self._request(
                "GET", f"/{quote(path, safe='/')}", params=params
            )
            try:
                documents.extend(
                    document(item) for item in response.get("documents", [])
                )
                if not (token := response.get("nextPageToken")):
                    return documents
                if not isinstance(token, str) or token in seen_tokens:
                    raise ValueError
            except (AttributeError, TypeError, ValueError):
                raise ApiError from None
            seen_tokens.add(token)
            params["pageToken"] = token

    async def babies(self) -> dict[str, Baby]:
        """Discover profiles owned by the account or shared through accepted invites."""
        await self.auth.access_token()
        base = f"userData/{self.auth.user_id}"
        owned, shared = await gather(
            self.list_documents(f"{base}/createdBabies"),
            self.list_documents(f"{base}/acceptedInvites"),
        )
        ids = set()
        for membership in (*owned, *shared):
            if not flag(membership.fields.get("deleted")):
                uid = membership.fields.get("babyUid", membership.uid)
                if (
                    isinstance(uid, str)
                    and "/" not in uid
                    and (uid := uid.removeprefix("babyUid_"))
                ):
                    ids.add(uid)
        profiles = await gather(*(self._baby(uid) for uid in sorted(ids)))
        return {profile.uid: profile for profile in profiles if profile is not None}

    async def _baby(self, uid: str) -> Baby | None:
        try:
            profile = await self.get(f"babyData/babyUid_{uid}", ("name", "deleted"))
        except ApiError as err:
            if err.status == 403:
                return None
            raise
        if profile and not flag(profile.fields.get("deleted")):
            return Baby(uid, str(profile.fields.get("name") or "Baby Daybook"))
        return None

    async def activity_changes(
        self, baby: Baby, since: datetime
    ) -> list[Document] | None:
        """Read synchronization changes or request a full read on query limits."""
        try:
            rows = await self._request(
                "POST",
                f"/{quote(baby.path, safe='/')}:runQuery",
                json={
                    "structuredQuery": {
                        "from": [{"collectionId": "dailyActions"}],
                        "where": {
                            "fieldFilter": {
                                "field": {"fieldPath": "svt"},
                                "op": "GREATER_THAN_OR_EQUAL",
                                "value": {
                                    "timestampValue": since.astimezone(UTC)
                                    .isoformat()
                                    .replace("+00:00", "Z")
                                },
                            }
                        },
                        "limit": CHANGE_LIMIT,
                    }
                },
            )
        except ApiError as err:
            if err.status in (400, 403, 404):
                return None
            raise
        try:
            changed = [document(row["document"]) for row in rows if "document" in row]
        except (KeyError, TypeError):
            raise ApiError from None
        return changed if len(changed) < CHANGE_LIMIT else None

    async def write(
        self,
        path: str,
        fields: Mapping[str, str | bool | int | float | None],
        *,
        update_time: str | None = None,
    ) -> None:
        """Create a record or patch its fields with a Firestore version check."""
        write = {
            "update": {
                "name": f"{PROJECT_DOCUMENTS}/{path}",
                "fields": {
                    key: encode(value)
                    for key, value in fields.items()
                    if value is not None
                },
            },
            "updateTransforms": [
                {"fieldPath": "svt", "setToServerValue": "REQUEST_TIME"}
            ],
            "currentDocument": {"exists": False}
            if update_time is None
            else {"updateTime": update_time},
        }
        if update_time is not None:
            write["updateMask"] = {"fieldPaths": list(fields)}
        await self._request("POST", ":commit", json={"writes": [write]})
