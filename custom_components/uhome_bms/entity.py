"""Base entities for the Uhome / AOBOET BMS monitor."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from . import protocol
from .const import DOMAIN, MANUFACTURER, signal_update
from .hub import UhomeBmsHub


def system_device_info(hub: UhomeBmsHub) -> DeviceInfo:
    """Device representing the whole battery system / stream."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{hub.entry_id}_system")},
        name="Uhome BMS",
        manufacturer=MANUFACTURER,
        model="Battery system (local stream)",
    )


def pack_label(address: int) -> str:
    """Human label for a pack address."""
    if address == protocol.MASTER_ADDRESS:
        return "A0 (master)"
    return f"{address:02X}"


def pack_device_info(hub: UhomeBmsHub, pack: protocol.PackState) -> DeviceInfo:
    """Device for one battery pack."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{hub.entry_id}_{pack.serial}")},
        name=f"Uhome BMS pack {pack_label(pack.address)}",
        manufacturer=MANUFACTURER,
        model="LFP battery pack (15S)",
        serial_number=pack.serial,
        via_device=(DOMAIN, f"{hub.entry_id}_system"),
    )


class UhomeBmsEntity(Entity):
    """Push entity refreshed on every decoded frame."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: UhomeBmsHub) -> None:
        """Initialize."""
        self.hub = hub

    async def async_added_to_hass(self) -> None:
        """Subscribe to hub updates."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_update(self.hub.entry_id), self.async_write_ha_state
            )
        )


class UhomeBmsPackEntity(UhomeBmsEntity):
    """Entity bound to one pack."""

    def __init__(self, hub: UhomeBmsHub, address: int) -> None:
        """Initialize."""
        super().__init__(hub)
        self.address = address
        pack = hub.packs[address]
        self.serial = pack.serial
        self._attr_device_info = pack_device_info(hub, pack)

    @property
    def pack(self) -> protocol.PackState | None:
        """Current pack state (None if the pack disappeared)."""
        pack = self.hub.packs.get(self.address)
        if pack is None or pack.serial != self.serial:
            return None
        return pack

    @property
    def available(self) -> bool:
        """Available while fresh data arrives for this pack."""
        return self.hub.data_fresh and self.pack is not None
