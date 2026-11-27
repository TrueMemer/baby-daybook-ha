"""Baby Daybook integration for Home Assistant."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import DaybookApi
from .auth import FirebaseAuth
from .const import CONF_REFRESH_TOKEN, DOMAIN, PLATFORMS
from .coordinator import BabyDaybookConfigEntry, DaybookCoordinator
from .services import async_register_actions

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register actions regardless of whether an account is loaded."""
    async_register_actions(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BabyDaybookConfigEntry) -> bool:
    """Restore the account and start the entity platforms."""
    if entry.unique_id is None:
        return False

    @callback
    def persist(refresh_token: str) -> None:
        if entry.state in (ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.LOADED):
            hass.config_entries.async_update_entry(
                entry, data={CONF_REFRESH_TOKEN: refresh_token}
            )

    auth = FirebaseAuth(
        async_get_clientsession(hass),
        entry.data[CONF_REFRESH_TOKEN],
        entry.unique_id,
        persist,
    )
    coordinator = DaybookCoordinator(hass, entry, DaybookApi(auth))
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: BabyDaybookConfigEntry
) -> bool:
    """Unload the config entry's entities and listeners."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
