"""Baby Daybook timestamps, daily totals, and measurements."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import (
    UnitOfLength,
    UnitOfMass,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import BOTTLE, BREASTFEEDING, DIAPER, PUMP, SLEEP
from .coordinator import BabyDaybookConfigEntry, BabyState
from .entity import DaybookEntity, async_add_profiles

PARALLEL_UPDATES = 0


def timestamp(value: int) -> datetime | None:
    return (
        datetime.fromtimestamp(value / 1000, UTC)
        if 0 < value < 253402300800000
        else None
    )


def last_time(state: BabyState, key: str) -> datetime | None:
    return timestamp(row.start) if (row := state.latest.get(key)) else None


@dataclass(frozen=True, kw_only=True)
class DaybookSensorDescription(SensorEntityDescription):
    value: Callable[[BabyState], datetime | float | int | None]


SENSORS = (
    *(
        DaybookSensorDescription(
            key=key,
            device_class=SensorDeviceClass.TIMESTAMP,
            value=lambda state, kind=kind: last_time(state, kind),
        )
        for key, kind in (
            ("last_activity", "*"),
            ("last_feed", "feed"),
            ("last_bottle", BOTTLE),
            ("last_breastfeeding", BREASTFEEDING),
            ("last_diaper", DIAPER),
            ("last_sleep_start", SLEEP),
            ("last_pump", PUMP),
        )
    ),
    DaybookSensorDescription(
        key="last_sleep_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda state: (
            timestamp(state.last_sleep.end) if state.last_sleep else None
        ),
    ),
    DaybookSensorDescription(
        key="last_sleep_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        value=lambda state: (
            (
                state.last_sleep.duration
                or max(0, state.last_sleep.end - state.last_sleep.start)
            )
            // 1000
            if state.last_sleep
            else None
        ),
    ),
    DaybookSensorDescription(
        key="last_bottle_volume",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        value=lambda state: (
            row.volume if (row := state.latest.get(BOTTLE)) and row.volume > 0 else None
        ),
    ),
    DaybookSensorDescription(
        key="last_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value=lambda state: (
            row.temperature
            if (row := state.latest.get("temperature")) and row.temperature
            else None
        ),
    ),
    *(
        DaybookSensorDescription(
            key=f"today_{key}",
            device_class=device_class,
            native_unit_of_measurement=unit,
            icon=icon,
            value=lambda state, key=key: state.today[key],
        )
        for key, device_class, unit, icon in (
            ("feeds", None, None, "mdi:baby-bottle-outline"),
            ("diapers", None, None, "mdi:baby-face-outline"),
            ("bottle_volume", SensorDeviceClass.VOLUME, UnitOfVolume.MILLILITERS, None),
            ("pump_volume", SensorDeviceClass.VOLUME, UnitOfVolume.MILLILITERS, None),
            (
                "sleep_seconds",
                SensorDeviceClass.DURATION,
                UnitOfTime.SECONDS,
                "mdi:sleep",
            ),
        )
    ),
    *(
        DaybookSensorDescription(
            key=key,
            device_class=device_class,
            native_unit_of_measurement=unit,
            value=lambda state, field=field: state.growth.get(field),
        )
        for key, field, device_class, unit in (
            ("weight", "weight", SensorDeviceClass.WEIGHT, UnitOfMass.KILOGRAMS),
            ("height", "height", SensorDeviceClass.DISTANCE, UnitOfLength.CENTIMETERS),
            (
                "head_size",
                "headSize",
                SensorDeviceClass.DISTANCE,
                UnitOfLength.CENTIMETERS,
            ),
        )
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BabyDaybookConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors for each accessible profile."""
    coordinator = entry.runtime_data
    async_add_profiles(
        coordinator,
        async_add_entities,
        lambda state: (
            DaybookSensor(coordinator, state, description) for description in SENSORS
        ),
    )


class DaybookSensor(DaybookEntity, SensorEntity):
    """A reading derived from the coordinator snapshot."""

    entity_description: DaybookSensorDescription

    def __init__(
        self, coordinator, state, description: DaybookSensorDescription
    ) -> None:
        self.entity_description = description
        super().__init__(coordinator, state, description.key)

    @property
    def native_value(self) -> datetime | float | int | None:
        return (
            self.entity_description.value(state)
            if (state := self.baby_state) and state.available
            else None
        )
