"""Raw capture switch for the Uhome / AOBOET BMS monitor."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import UhomeBmsConfigEntry
from .entity import UhomeBmsEntity, system_device_info
from .hub import UhomeBmsHub

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UhomeBmsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the capture switch."""
    async_add_entities([UhomeBmsCaptureSwitch(entry.runtime_data)])


class UhomeBmsCaptureSwitch(UhomeBmsEntity, SwitchEntity):
    """Turn on to log the raw stream for the configured number of hours."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "raw_capture"

    def __init__(self, hub: UhomeBmsHub) -> None:
        """Initialize."""
        super().__init__(hub)
        self._attr_unique_id = f"{hub.entry_id}_raw_capture"
        self._attr_device_info = system_device_info(hub)

    @property
    def is_on(self) -> bool:
        """Capture running."""
        return self.hub.capture_active

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Where and until when."""
        return {
            "capture_until": (
                self.hub.capture_until.isoformat() if self.hub.capture_until else None
            ),
            "capture_dir": str(self.hub.capture_dir) if self.hub.capture_dir else None,
            "default_hours": self.hub.default_capture_hours,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start a capture of the default duration."""
        await self.hub.async_start_capture()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop the capture."""
        await self.hub.async_stop_capture()
