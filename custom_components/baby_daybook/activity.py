"""Activity states and native Baby Daybook timer transitions."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from secrets import choice
from string import ascii_letters, digits
from typing import Any

from .api import Document, flag
from .const import ALL_SIDES, BREASTFEEDING, PUMP


class ActivityError(Exception):
    """An activity cannot be written with the submitted fields or timer state."""

    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(key)


def number(value: Any) -> float | int:
    """Read a finite native measurement or the app's zero default."""
    return value if type(value) in (int, float) and isfinite(value) else 0


@dataclass(frozen=True)
class Activity:
    """The activity fields needed for states and timers."""

    uid: str
    type: str
    start: int
    end: int
    pause: int
    running: bool
    duration: int
    left: int
    right: int
    side: str
    volume: float
    temperature: float

    @property
    def active(self) -> bool:
        """Include a paused timer until it is stopped."""
        return self.running or self.pause > 0 and self.end == 0

    @classmethod
    def from_document(cls, doc: Document) -> Activity | None:
        f = doc.fields
        start = int(number(f.get("startMillis")))
        activity_type = f.get("type")
        if (
            flag(f.get("deleted"))
            or not isinstance(activity_type, str)
            or not (0 < start < 253402300800000)
        ):
            return None
        return cls(
            doc.uid,
            activity_type,
            start,
            int(number(f.get("endMillis"))),
            int(number(f.get("pauseMillis"))),
            flag(f.get("inProgress")),
            int(number(f.get("duration"))),
            int(number(f.get("leftDuration"))),
            int(number(f.get("rightDuration"))),
            str(f.get("side", "")),
            number(f.get("volume")),
            number(f.get("temperature")),
        )

    def timer_patch(self, operation: str, now: int, side: str | None) -> dict | None:
        """Return a native timer patch. None represents a repeated action."""
        if operation == "pause":
            return {"pauseMillis": now, "inProgress": 0} if self.running else None
        if operation == "resume":
            if self.running:
                return None
            return {
                "startMillis": self.start + max(0, now - self.pause),
                "pauseMillis": None,
                "inProgress": 1,
            }
        if operation == "switch_side":
            if self.type != BREASTFEEDING or not side or not self.running:
                raise ActivityError("invalid_side")
            if self.side == side:
                return None
            return {**self._side_patch(now), "side": side}
        end = min(now, self.pause) if not self.running else now
        return {
            **self._side_patch(end),
            "endMillis": end,
            "duration": max(0, end - self.start),
            "inProgress": 0,
            "pauseMillis": None,
        }

    def _side_patch(self, end: int) -> dict[str, int]:
        if self.type not in (BREASTFEEDING, PUMP) or self.side not in ALL_SIDES:
            return {}
        elapsed = max(0, end - self.start - self.left - self.right)
        return {
            "leftDuration": self.left
            + (elapsed if self.side in ("left", "both") else 0),
            "rightDuration": self.right
            + (elapsed if self.side in ("right", "both") else 0),
        }


def new_activity(
    baby_uid: str,
    user_uid: str,
    activity_type: str,
    start: int,
    now: int,
    **fields: Any,
) -> dict:
    """Build a rev 4 record with the same defaults as the SDK's point logger."""
    return {
        "uid": "".join(choice(ascii_letters + digits) for _ in range(32)),
        "userUid": user_uid,
        "babyUid": baby_uid,
        "type": activity_type,
        "startMillis": start,
        "updatedMillis": now,
        "rev": 4,
        "groupUid": "",
        "notes": "",
        "inProgress": 0,
        "endMillis": 0,
        "duration": 0,
        "pauseMillis": 0,
        "leftDuration": 0,
        "rightDuration": 0,
        "side": "",
        "reaction": "",
        "amount": 0,
        "amountUnit": "",
        "temperature": 0,
        "hairWash": 0,
        "volume": 0,
        "pee": 0,
        "poo": 0,
        **fields,
    }
