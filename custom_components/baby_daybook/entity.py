"""Device identity and profile discovery shared by Baby Daybook platforms."""

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import BabyState, DaybookCoordinator, profile_id


class DaybookEntity(CoordinatorEntity[DaybookCoordinator]):
    """One entity on a Baby Daybook profile."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: DaybookCoordinator, state: BabyState, key: str
    ) -> None:
        super().__init__(coordinator)
        self.baby_uid = state.baby.uid
        ident = profile_id(coordinator, self.baby_uid)
        self._attr_unique_id = f"{ident}:{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, ident)},
            name=state.baby.name,
            manufacturer="Baby Daybook",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def baby_state(self) -> BabyState | None:
        """Return the latest state if the baby is still shared with the account."""
        return self.coordinator.data.get(self.baby_uid)

    @property
    def available(self) -> bool:
        return super().available and bool(self.baby_state and self.baby_state.available)


@callback
def async_add_profiles(
    coordinator: DaybookCoordinator,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[BabyState], Iterable[DaybookEntity]],
) -> None:
    """Create each profile's entities once, including profiles shared later."""
    seen = set()

    @callback
    def add_new() -> None:
        for uid, state in coordinator.data.items():
            if uid not in seen:
                seen.add(uid)
                async_add_entities(list(factory(state)))

    add_new()
    coordinator.config_entry.async_on_unload(coordinator.async_add_listener(add_new))
