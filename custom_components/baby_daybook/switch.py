"""Start and stop the Baby Daybook sleep and breastfeeding timers."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import BREASTFEEDING, SLEEP
from .coordinator import BabyDaybookConfigEntry, BabyState, DaybookCoordinator
from .entity import DaybookEntity, async_add_profiles
from .services import async_execute

PARALLEL_UPDATES = 1
TIMERS = {SLEEP: "mdi:sleep", BREASTFEEDING: "mdi:mother-nurse"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BabyDaybookConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the timer controls."""
    coordinator = entry.runtime_data
    async_add_profiles(
        coordinator,
        async_add_entities,
        lambda state: (DaybookTimerSwitch(coordinator, state, kind) for kind in TIMERS),
    )


class DaybookTimerSwitch(DaybookEntity, SwitchEntity):
    """One shared timer. A paused timer is still active."""

    def __init__(
        self, coordinator: DaybookCoordinator, state: BabyState, kind: str
    ) -> None:
        super().__init__(coordinator, state, kind)
        self.kind = kind
        self._attr_icon = TIMERS[kind]

    @property
    def is_on(self) -> bool | None:
        return (
            self.kind in state.timers
            if (state := self.baby_state) and state.available
            else None
        )

    @property
    def extra_state_attributes(self) -> dict:
        state = self.baby_state
        row = state.timers.get(self.kind) if state and state.available else None
        if not row:
            return {"timer_state": "idle"} if state and state.available else {}
        attrs = {"timer_state": "running" if row.running else "paused"}
        if self.kind == BREASTFEEDING and row.side:
            attrs["side"] = row.side
        return attrs

    async def async_turn_on(self, **kwargs) -> None:
        await async_execute(
            self.coordinator, self.coordinator.timer(self.baby_uid, self.kind, "start")
        )

    async def async_turn_off(self, **kwargs) -> None:
        await async_execute(
            self.coordinator, self.coordinator.timer(self.baby_uid, self.kind, "stop")
        )
