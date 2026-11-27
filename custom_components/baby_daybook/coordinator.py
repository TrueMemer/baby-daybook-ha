"""Poll Baby Daybook and apply activity changes."""

from __future__ import annotations

import logging
from asyncio import Lock, gather
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .activity import Activity, ActivityError, new_activity, number
from .api import Baby, DaybookApi, Document, flag
from .auth import ApiError, AuthError
from .const import (
    ALL_SIDES,
    BOTTLE,
    BREASTFEEDING,
    CONF_FEEDING_SIDE,
    CONF_POLL_INTERVAL,
    DEFAULT_FEEDING_SIDE,
    DEFAULT_POLL_INTERVAL,
    DIAPER,
    FEEDING_TYPES,
    PUMP,
    SIDES,
    SLEEP,
)

_LOGGER = logging.getLogger(__name__)
FULL_REFRESH = timedelta(hours=12)
OVERLAP = timedelta(seconds=30)
GROWTH_FIELDS = ("weight", "height", "headSize")


def millis(value: datetime) -> int:
    """Convert an aware timestamp to Firebase milliseconds."""
    return int(value.timestamp() * 1000)


def latest(current: Activity | None, candidate: Activity) -> Activity:
    """Order by start time, with a stable ID tie-breaker."""
    return (
        min(current, candidate, key=lambda row: (-row.start, row.uid))
        if current
        else candidate
    )


@dataclass(frozen=True)
class BabyState:
    """The fields Home Assistant exposes for one profile."""

    baby: Baby
    latest: dict[str, Activity]
    timers: dict[str, Activity]
    today: dict[str, int | float]
    growth: dict[str, float]
    last_sleep: Activity | None
    available: bool = True


@dataclass
class ActivityCache:
    """The activity index and the beginning of each successful read."""

    activities: dict[str, Activity]
    checked_at: datetime
    full_at: datetime


type BabyDaybookConfigEntry = ConfigEntry[DaybookCoordinator]


def profile_id(coordinator: DaybookCoordinator, uid: str) -> str:
    """Identify a profile within its account without exposing cloud IDs."""
    return sha256(f"{coordinator.account_id}:{uid}".encode()).hexdigest()


def summarize(
    baby: Baby,
    activities: dict[str, Activity],
    growth: dict[str, float],
    now: datetime,
    timezone: ZoneInfo,
) -> BabyState:
    """Calculate local-day counts and sleep overlap."""
    day_start = millis(
        now.astimezone(timezone).replace(hour=0, minute=0, second=0, microsecond=0)
    )
    current = millis(now)
    newest = {}
    timers = {}
    last_sleep = None
    today: dict[str, int | float] = {
        "feeds": 0,
        "diapers": 0,
        "bottle_volume": 0,
        "pump_volume": 0,
        "sleep_seconds": 0,
    }

    for row in activities.values():
        if row.start <= current + 60_000:
            newest[row.type] = latest(newest.get(row.type), row)
            newest["*"] = latest(newest.get("*"), row)
            if row.type in FEEDING_TYPES:
                newest["feed"] = latest(newest.get("feed"), row)
            if row.active:
                timers[row.type] = latest(timers.get(row.type), row)

        if day_start <= row.start <= current:
            today["feeds"] += row.type in FEEDING_TYPES
            today["diapers"] += row.type == DIAPER
            if row.type == BOTTLE:
                today["bottle_volume"] += row.volume
            if row.type == PUMP:
                today["pump_volume"] += row.volume

        if row.type == SLEEP:
            if not row.active and 0 < row.end <= current:
                last_sleep = latest(last_sleep, row)
            end = (
                current
                if row.running
                else min(current, row.pause if row.active else row.end)
            )
            overlap = max(0, end - max(day_start, row.start))
            if not row.active and row.duration > 0:
                overlap = min(overlap, row.duration)
            today["sleep_seconds"] += overlap // 1000

    return BabyState(baby, newest, timers, today, growth, last_sleep)


class DaybookCoordinator(DataUpdateCoordinator[dict[str, BabyState]]):
    """Own one authenticated Firebase connection and serialize local writes."""

    def __init__(
        self, hass: HomeAssistant, entry: BabyDaybookConfigEntry, api: DaybookApi
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="Baby Daybook",
            always_update=False,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
            ),
        )
        self.api = api
        self.account_id = entry.unique_id or entry.entry_id
        self.feeding_side = entry.options.get(CONF_FEEDING_SIDE, DEFAULT_FEEDING_SIDE)
        self._cache: dict[str, ActivityCache] = {}
        self._lock = Lock()

    async def _async_update_data(self) -> dict[str, BabyState]:
        async with self._lock:
            try:
                babies = await self.api.babies()
                states = {}
                for uid, baby in babies.items():
                    try:
                        rows = await self._activities(baby)
                    except ApiError as err:
                        if err.status != 403:
                            raise
                        self._cache.pop(uid, None)
                        states[uid] = BabyState(baby, {}, {}, {}, {}, None, False)
                        continue
                    growth = await self._growth(baby)
                    timezone = ZoneInfo(self.hass.config.time_zone)
                    states[uid] = summarize(
                        baby, rows, growth, dt_util.utcnow(), timezone
                    )
                self._cache = {
                    uid: cache for uid, cache in self._cache.items() if uid in babies
                }
                return states
            except AuthError:
                raise ConfigEntryAuthFailed("Baby Daybook sign-in expired") from None
            except ApiError as err:
                raise UpdateFailed(str(err)) from None

    async def _activities(self, baby: Baby) -> dict[str, Activity]:
        checked = dt_util.utcnow()
        cache = self._cache.get(baby.uid)
        rows = None
        if cache and checked - cache.full_at < FULL_REFRESH:
            rows = await self.api.activity_changes(baby, cache.checked_at - OVERLAP)
        if rows is None:
            full_at = checked
            rows = await self.api.list_documents(f"{baby.path}/dailyActions")
            activities = {}
        else:
            full_at = cache.full_at
            activities = cache.activities.copy()

        for row in rows:
            if activity := Activity.from_document(row):
                activities[row.uid] = activity
            else:
                activities.pop(row.uid, None)
        self._cache[baby.uid] = ActivityCache(activities, checked, full_at)
        return activities

    async def _growth(self, baby: Baby) -> dict[str, float]:
        try:
            docs = await self.api.list_documents(f"{baby.path}/growth")
        except ApiError as err:
            if err.status == 403:
                return {}
            raise
        results = {}
        for doc in sorted(
            docs, key=lambda row: number(row.fields.get("dateMillis")), reverse=True
        ):
            if flag(doc.fields.get("deleted")):
                continue
            for key in GROWTH_FIELDS:
                if (value := number(doc.fields.get(key))) > 0:
                    results.setdefault(key, value)
        return results

    def _baby(self, uid: str) -> Baby:
        state = (self.data or {}).get(uid)
        if not state or not state.available:
            raise ActivityError("baby_unavailable")
        return state.baby

    async def _type(self, baby: Baby, activity_type: str, group: str = "") -> Document:
        activity = await self.api.get(f"{baby.path}/daTypes/{activity_type}")
        category = await self.api.get(f"{baby.path}/groups/{group}") if group else None
        if not activity or flag(activity.fields.get("deleted")):
            raise ActivityError("unknown_type")
        if group and (
            not category
            or flag(category.fields.get("deleted"))
            or category.fields.get("daType") != activity_type
        ):
            raise ActivityError("invalid_group")
        return activity

    async def catalog(self, uid: str) -> dict:
        """Return IDs and fields required to call actions for custom types."""
        baby = self._baby(uid)
        types, groups = await gather(
            self.api.list_documents(f"{baby.path}/daTypes"),
            self.api.list_documents(f"{baby.path}/groups"),
        )
        by_type = {}
        for group in groups:
            if not flag(group.fields.get("deleted")):
                by_type.setdefault(group.fields.get("daType"), []).append(
                    {
                        "id": group.uid,
                        "name": group.fields.get("title") or group.uid,
                    }
                )
        return {
            "activity_types": [
                {
                    "id": item.uid,
                    "name": item.fields.get("title") or item.uid,
                    "uses_timer": flag(item.fields.get("hasDuration")),
                    "has_amount": flag(item.fields.get("hasAmount")),
                    "has_reaction": flag(item.fields.get("hasReaction")),
                    "groups": by_type.get(item.uid, []),
                }
                for item in types
                if not flag(item.fields.get("deleted"))
            ]
        }

    async def log_activity(
        self, uid: str, activity_type: str, start: datetime | None = None, **fields
    ) -> str:
        """Validate a point event and save through Firestore's server timestamp."""
        async with self._lock:
            baby = self._baby(uid)
            definition = await self._type(
                baby, activity_type, fields.get("groupUid", "")
            )
            if flag(definition.fields.get("hasDuration")):
                raise ActivityError("type_uses_timer")
            if (
                ("volume" in fields and activity_type not in (BOTTLE, PUMP, "drink"))
                or ("amount" in fields and not flag(definition.fields.get("hasAmount")))
                or ("amount" in fields) != ("amountUnit" in fields)
                or (
                    "reaction" in fields
                    and not flag(definition.fields.get("hasReaction"))
                )
                or ("side" in fields and activity_type != PUMP)
                or ("temperature" in fields and activity_type != "temperature")
                or (
                    {"pee", "poo"} & fields.keys()
                    and activity_type not in (DIAPER, "potty")
                )
                or ("hairWash" in fields and activity_type != "bath")
            ):
                raise ActivityError("invalid_fields")
            now = millis(dt_util.utcnow())
            activity = new_activity(
                uid,
                self.api.auth.user_id,
                activity_type,
                millis(start) if start else now,
                now,
                **fields,
            )
            if not 0 < activity["startMillis"] < 253402300800000:
                raise ActivityError("invalid_time")
            await self.api.write(
                f"{baby.path}/dailyActions/{activity['uid']}", activity
            )
        await self.async_refresh()
        return activity["uid"]

    async def timer(
        self, uid: str, activity_type: str, operation: str, side: str | None = None
    ) -> str | None:
        """Change an active timer using a fresh record and a write precondition."""
        activity_uid = None
        async with self._lock:
            baby = self._baby(uid)
            if side and (
                activity_type not in (BREASTFEEDING, PUMP)
                or operation not in ("start", "switch_side")
                or side not in (SIDES if activity_type == BREASTFEEDING else ALL_SIDES)
            ):
                raise ActivityError("invalid_side")
            rows = await self._activities(baby)
            active = min(
                (
                    row
                    for row in rows.values()
                    if row.type == activity_type and row.active
                ),
                key=lambda row: (-row.start, row.uid),
                default=None,
            )
            now = millis(dt_util.utcnow())
            if operation == "start" and not active:
                definition = await self._type(baby, activity_type)
                if not flag(definition.fields.get("hasDuration")):
                    raise ActivityError("type_has_no_timer")
                if activity_type == BREASTFEEDING:
                    side = side or self.feeding_side
                record = new_activity(
                    uid,
                    self.api.auth.user_id,
                    activity_type,
                    now,
                    now,
                    inProgress=1,
                    side=side or "",
                )
                activity_uid = record["uid"]
                await self.api.write(f"{baby.path}/dailyActions/{activity_uid}", record)
            elif active:
                activity_uid = active.uid
                if operation != "start":
                    await self._update_timer(baby, active, operation, now, side)
            elif operation != "stop":
                raise ActivityError("no_active_timer")
        await self.async_refresh()
        return activity_uid

    async def _update_timer(
        self, baby: Baby, active: Activity, operation: str, now: int, side: str | None
    ) -> None:
        path = f"{baby.path}/dailyActions/{active.uid}"
        document = await self.api.get(path)
        row = Activity.from_document(document) if document else None
        if not row or not row.active:
            if operation == "stop":
                return
            raise ActivityError("no_active_timer")
        if not (patch := row.timer_patch(operation, now, side)):
            return
        if not document.update_time:
            raise ActivityError("timer_changed")
        try:
            await self.api.write(
                path, {**patch, "updatedMillis": now}, update_time=document.update_time
            )
        except ApiError as err:
            if err.status in (409, 412) or err.code == "FAILED_PRECONDITION":
                raise ActivityError("timer_changed") from None
            raise
