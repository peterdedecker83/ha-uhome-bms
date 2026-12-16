"""Unofficial local monitor for Uhome / AOBOET battery BMS data.

Not affiliated with, endorsed by or supported by Uhome Smart Energy, AOBO
or any installer. Read-only: this integration never sends data to the BMS.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import (
    Event,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import yaml as yaml_util
import voluptuous as vol

from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_DURATION_HOURS,
    ATTR_LANGUAGE,
    DOMAIN,
    MAX_CAPTURE_HOURS,
    SERVICE_DASHBOARD_CARD,
    SERVICE_START_CAPTURE,
    SERVICE_STOP_CAPTURE,
)
from .dashboard import build_card
from .hub import UhomeBmsHub

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type UhomeBmsConfigEntry = ConfigEntry[UhomeBmsHub]

START_CAPTURE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_DURATION_HOURS): vol.All(
            vol.Coerce(float), vol.Range(min=0.1, max=MAX_CAPTURE_HOURS)
        ),
    }
)
STOP_CAPTURE_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string})
DASHBOARD_CARD_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_LANGUAGE): vol.In(["en", "nl"]),
    }
)


def _hubs_for_call(hass: HomeAssistant, call: ServiceCall) -> list[UhomeBmsHub]:
    entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
    entries = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.state is ConfigEntryState.LOADED
        and (entry_id is None or e.entry_id == entry_id)
    ]
    if not entries:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_loaded_entry"
        )
    return [e.runtime_data for e in entries]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the capture actions."""

    async def _start(call: ServiceCall) -> None:
        for hub in _hubs_for_call(hass, call):
            await hub.async_start_capture(call.data.get(ATTR_DURATION_HOURS))

    async def _stop(call: ServiceCall) -> None:
        for hub in _hubs_for_call(hass, call):
            await hub.async_stop_capture()

    hass.services.async_register(
        DOMAIN, SERVICE_START_CAPTURE, _start, schema=START_CAPTURE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_STOP_CAPTURE, _stop, schema=STOP_CAPTURE_SCHEMA
    )

    async def _card(call: ServiceCall) -> ServiceResponse:
        hub = _hubs_for_call(hass, call)[0]
        card = build_card(hass, hub, call.data.get(ATTR_LANGUAGE))
        return {"yaml": yaml_util.dump(card), "card": card}

    hass.services.async_register(
        DOMAIN,
        SERVICE_DASHBOARD_CARD,
        _card,
        schema=DASHBOARD_CARD_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UhomeBmsConfigEntry) -> bool:
    """Start the listener for one config entry."""
    hub = UhomeBmsHub(hass, entry.entry_id, dict(entry.data), dict(entry.options))
    try:
        await hub.async_start()
    except OSError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="port_in_use",
            translation_placeholders={"port": str(hub.port), "error": str(err)},
        ) from err
    entry.runtime_data = hub
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_update))
    # Ghost devices with a malformed serial (left by versions before 0.3.0).
    # Devices with a valid but unlisted serial are removed once the master
    # sends its serial list.
    hub.async_remove_stale_devices()

    async def _flush_on_stop(_event: Event) -> None:
        # Config entries are not unloaded on shutdown: flush the capture.
        await hub.async_flush_capture()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _flush_on_stop)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload_on_update(hass: HomeAssistant, entry: UhomeBmsConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: UhomeBmsConfigEntry) -> bool:
    """Stop the listener."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: UhomeBmsConfigEntry, device: DeviceEntry
) -> bool:
    """Allow deleting a pack device that is not part of the live stream.

    The system device and packs that currently send data cannot be removed
    (they would come back immediately).
    """
    hub = entry.runtime_data
    active = {f"{entry.entry_id}_system"} | {
        f"{entry.entry_id}_{pack.serial}" for pack in hub.packs.values()
    }
    return not any(
        domain == DOMAIN and identifier in active
        for domain, identifier in device.identifiers
    )
