"""Connectivity binary sensor for the Uhome / AOBOET BMS monitor."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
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
    """Set up the connectivity sensor."""
    async_add_entities([UhomeBmsConnected(entry.runtime_data)])


class UhomeBmsConnected(UhomeBmsEntity, BinarySensorEntity):
    """On while the WiFi module holds a connection and data is fresh."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "stream_connected"

    def __init__(self, hub: UhomeBmsHub) -> None:
        """Initialize."""
        super().__init__(hub)
        self._attr_unique_id = f"{hub.entry_id}_stream_connected"
        self._attr_device_info = system_device_info(hub)

    @property
    def is_on(self) -> bool:
        """Connected and receiving."""
        return self.hub.connected and self.hub.data_fresh

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Connection details."""
        return {
            "peers": sorted(self.hub.active_peers),
            "listening_port": self.hub.port,
            "connections": self.hub.stats.connections,
            "rejected_connections": self.hub.stats.rejected_connections,
        }
