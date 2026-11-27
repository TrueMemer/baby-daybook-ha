"""Baby Daybook shortcuts for common diaper changes."""

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DIAPER
from .coordinator import BabyDaybookConfigEntry, BabyState, DaybookCoordinator
from .entity import DaybookEntity, async_add_profiles
from .services import async_execute

PARALLEL_UPDATES = 1
DIAPERS = {"wet": (1, 0), "dirty": (0, 1), "wet_and_dirty": (1, 1)}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BabyDaybookConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a button for each quick diaper entry."""
    coordinator = entry.runtime_data
    async_add_profiles(
        coordinator,
        async_add_entities,
        lambda state: (
            DaybookDiaperButton(coordinator, state, kind) for kind in DIAPERS
        ),
    )


class DaybookDiaperButton(DaybookEntity, ButtonEntity):
    """Log one diaper event when pressed."""

    _attr_icon = "mdi:baby-face-outline"

    def __init__(
        self, coordinator: DaybookCoordinator, state: BabyState, kind: str
    ) -> None:
        super().__init__(coordinator, state, f"diaper_{kind}")
        self.pee, self.poo = DIAPERS[kind]

    async def async_press(self) -> None:
        await async_execute(
            self.coordinator,
            self.coordinator.log_activity(
                self.baby_uid,
                DIAPER,
                pee=self.pee,
                poo=self.poo,
            ),
        )
