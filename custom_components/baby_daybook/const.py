"""Constants for the Baby Daybook integration."""

from homeassistant.const import Platform

DOMAIN = "baby_daybook"
PLATFORMS = (Platform.SENSOR, Platform.SWITCH, Platform.BUTTON)
CONF_REFRESH_TOKEN = "refresh_token"
CONF_POLL_INTERVAL = "poll_interval"
CONF_FEEDING_SIDE = "feeding_side"
DEFAULT_POLL_INTERVAL = 300
DEFAULT_FEEDING_SIDE = "left"

SLEEP = "sleeping"
BREASTFEEDING = "breastfeeding"
BOTTLE = "bottle"
DIAPER = "diaper_change"
PUMP = "pump"
FOOD = "food"
FEEDING_TYPES = frozenset({BREASTFEEDING, BOTTLE, FOOD})
SIDES = ("left", "right")
ALL_SIDES = (*SIDES, "both")
