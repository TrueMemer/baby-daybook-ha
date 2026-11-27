"""Redacted Baby Daybook diagnostics."""

from homeassistant.core import HomeAssistant

from .const import (
    CONF_FEEDING_SIDE,
    CONF_POLL_INTERVAL,
    DEFAULT_FEEDING_SIDE,
    DEFAULT_POLL_INTERVAL,
)
from .coordinator import BabyDaybookConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BabyDaybookConfigEntry
) -> dict:
    """Return availability metrics without credentials, IDs, or journal data."""
    coordinator = getattr(entry, "runtime_data", None)
    profiles = (coordinator.data or {}) if coordinator else {}
    return {
        "poll_interval_seconds": entry.options.get(
            CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL
        ),
        "default_feeding_side": entry.options.get(
            CONF_FEEDING_SIDE, DEFAULT_FEEDING_SIDE
        ),
        "profiles": len(profiles),
        "available_profiles": sum(state.available for state in profiles.values()),
        "last_update_success": coordinator.last_update_success if coordinator else None,
    }
