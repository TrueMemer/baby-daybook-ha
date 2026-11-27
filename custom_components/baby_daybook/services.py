"""Baby Daybook actions available to automations and scripts."""

from collections.abc import Awaitable
from math import isfinite
from typing import TypeVar

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .activity import ActivityError
from .auth import ApiError, AuthError
from .const import ALL_SIDES, BOTTLE, DIAPER, DOMAIN, SLEEP
from .coordinator import DaybookCoordinator, profile_id

T = TypeVar("T")
OPERATIONS = ("start", "stop", "pause", "resume", "switch_side")
IDENTIFIER = vol.All(cv.string, str.strip, vol.Match(r"^[^/\s?#]{1,150}$"))
NOTE = vol.All(cv.string, vol.Length(max=4000))
START = cv.datetime


def finite_float(value) -> float:
    """Accept a finite numeric value for an activity measurement."""
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        raise vol.Invalid("Expected a finite number") from None
    if not isfinite(number):
        raise vol.Invalid("Expected a finite number")
    return number


TEMPERATURE = vol.All(finite_float, vol.Range(min=-100, max=100))
VOLUME = vol.All(finite_float, vol.Range(min=0.01, max=5000))
AMOUNT = vol.All(finite_float, vol.Range(min=0))
COMMON_FIELDS = {
    vol.Required("baby"): cv.string,
    vol.Optional("start"): START,
    vol.Optional("notes"): NOTE,
}
ACTIVITY_FIELDS = {
    vol.Optional("group_id"): IDENTIFIER,
    vol.Optional("volume_ml"): VOLUME,
    vol.Optional("amount"): AMOUNT,
    vol.Optional("amount_unit"): vol.All(
        cv.string, str.strip, vol.Length(min=1, max=64)
    ),
    vol.Optional("reaction"): vol.In(("liked", "neutral", "disliked")),
    vol.Optional("side"): vol.In(ALL_SIDES),
    vol.Optional("temperature_c"): TEMPERATURE,
    vol.Optional("wet"): cv.boolean,
    vol.Optional("dirty"): cv.boolean,
    vol.Optional("hair_wash"): cv.boolean,
}
NATIVE_FIELDS = {
    "group_id": "groupUid",
    "volume_ml": "volume",
    "amount": "amount",
    "amount_unit": "amountUnit",
    "reaction": "reaction",
    "side": "side",
    "temperature_c": "temperature",
    "wet": "pee",
    "dirty": "poo",
    "hair_wash": "hairWash",
    "notes": "notes",
}
SCHEMAS = {
    "log_activity": vol.Schema(
        {
            **COMMON_FIELDS,
            **ACTIVITY_FIELDS,
            vol.Required("activity_type"): IDENTIFIER,
        }
    ),
    "log_bottle": vol.Schema(
        {
            **COMMON_FIELDS,
            vol.Required("volume_ml"): VOLUME,
            vol.Optional("group_id"): IDENTIFIER,
        }
    ),
    "log_diaper": vol.Schema(
        {
            **COMMON_FIELDS,
            vol.Optional("wet", default=False): cv.boolean,
            vol.Optional("dirty", default=False): cv.boolean,
        }
    ),
    "timer": vol.Schema(
        {
            vol.Required("baby"): cv.string,
            vol.Required("operation"): vol.In(OPERATIONS),
            vol.Optional("activity_type", default=SLEEP): IDENTIFIER,
            vol.Optional("side"): vol.In(ALL_SIDES),
        }
    ),
    "get_activity_types": vol.Schema({vol.Required("baby"): cv.string}),
}


async def async_execute(coordinator: DaybookCoordinator, operation: Awaitable[T]) -> T:
    """Convert API failures to localized Home Assistant errors."""
    try:
        return await operation
    except ActivityError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key=err.key
        ) from None
    except AuthError:
        coordinator.config_entry.async_start_reauth(coordinator.hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="session_expired"
        ) from None
    except ApiError as err:
        key = "permission_denied" if err.status == 403 else "cloud_error"
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key=key
        ) from None


async def _selected_baby(call: ServiceCall) -> tuple[DaybookCoordinator, str]:
    hass = call.hass
    device = dr.async_get(hass).async_get(call.data["baby"])
    if not device:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="baby_unavailable"
        )

    if call.context.user_id:
        user = await hass.auth.async_get_user(call.context.user_id)
        permission = (
            POLICY_READ if call.service == "get_activity_types" else POLICY_CONTROL
        )
        if not user or (
            not user.is_admin
            and not any(
                user.permissions.check_entity(entity.entity_id, permission)
                for entity in er.async_entries_for_device(er.async_get(hass), device.id)
                if entity.platform == DOMAIN and not entity.disabled
            )
        ):
            raise Unauthorized(context=call.context, permission=permission)

    for entry in hass.config_entries.async_entries(DOMAIN):
        if (
            entry.state is not ConfigEntryState.LOADED
            or entry.entry_id not in device.config_entries
        ):
            continue
        coordinator = entry.runtime_data
        for uid in coordinator.data:
            if (DOMAIN, profile_id(coordinator, uid)) in device.identifiers:
                return coordinator, uid
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="baby_unavailable"
    )


@callback
def async_register_actions(hass: HomeAssistant) -> None:
    """Expose write actions and the activity catalog in Developer Tools."""

    async def handle(call: ServiceCall) -> dict:
        coordinator, uid = await _selected_baby(call)
        data = call.data
        if call.service == "get_activity_types":
            return await async_execute(coordinator, coordinator.catalog(uid))
        if call.service == "timer":
            activity_uid = await async_execute(
                coordinator,
                coordinator.timer(
                    uid,
                    data["activity_type"],
                    data["operation"],
                    data.get("side"),
                ),
            )
        else:
            activity_type = {"log_bottle": BOTTLE, "log_diaper": DIAPER}.get(
                call.service,
                data.get("activity_type"),
            )
            start = data.get("start")
            if start and start.tzinfo is None:
                start = start.replace(
                    tzinfo=dt_util.get_time_zone(hass.config.time_zone)
                )
            fields = {
                native: int(data[key])
                if key in ("wet", "dirty", "hair_wash")
                else data[key]
                for key, native in NATIVE_FIELDS.items()
                if key in data
            }
            activity_uid = await async_execute(
                coordinator,
                coordinator.log_activity(uid, activity_type, start, **fields),
            )
        return {"activity_id": activity_uid}

    for name, schema in SCHEMAS.items():
        hass.services.async_register(
            DOMAIN,
            name,
            handle,
            schema,
            supports_response=SupportsResponse.ONLY
            if name == "get_activity_types"
            else SupportsResponse.OPTIONAL,
        )
