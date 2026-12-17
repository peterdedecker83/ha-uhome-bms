"""Sensors for the Uhome / AOBOET BMS monitor."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import UhomeBmsConfigEntry, protocol
from .const import signal_new_cells, signal_new_pack
from .entity import (
    UhomeBmsEntity,
    UhomeBmsPackEntity,
    pack_label,
    system_device_info,
)
from .hub import UhomeBmsHub

PARALLEL_UPDATES = 0


_MV = {
    "device_class": SensorDeviceClass.VOLTAGE,
    "native_unit_of_measurement": UnitOfElectricPotential.MILLIVOLT,
    "state_class": SensorStateClass.MEASUREMENT,
    "suggested_display_precision": 0,
}


@dataclass(frozen=True, kw_only=True)
class PackSensorDescription(SensorEntityDescription):
    """Pack sensor with a value function."""

    value_fn: Callable[[protocol.PackState], Any]


def _cell_fn(index: int) -> Callable[[protocol.PackState], Any]:
    return lambda pack: pack.cells_mv[index] if index < pack.cell_count else None


def cell_description(index: int) -> PackSensorDescription:
    """Description for cell ``index`` (0-based)."""
    return PackSensorDescription(
        key=f"cell_{index + 1}",
        translation_key="cell_voltage",
        translation_placeholders={"cell": str(index + 1)},
        value_fn=_cell_fn(index),
        **_MV,
    )


def _temp_fn(index: int) -> Callable[[protocol.PackState], Any]:
    return lambda pack: pack.temperatures[index] if pack.temperatures else None


PACK_SENSORS: tuple[PackSensorDescription, ...] = (
    PackSensorDescription(
        key="soc",
        translation_key="soc",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda pack: pack.soc,
    ),
    PackSensorDescription(
        key="voltage",
        translation_key="pack_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda pack: pack.summary.voltage if pack.summary else None,
    ),
    PackSensorDescription(
        key="current",
        translation_key="pack_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda pack: pack.summary.current if pack.summary else None,
    ),
    PackSensorDescription(
        key="power",
        translation_key="pack_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda pack: pack.summary.power if pack.summary else None,
    ),
    PackSensorDescription(
        key="cell_max", translation_key="cell_max", value_fn=lambda p: p.cell_max_mv, **_MV
    ),
    PackSensorDescription(
        key="cell_min", translation_key="cell_min", value_fn=lambda p: p.cell_min_mv, **_MV
    ),
    PackSensorDescription(
        key="cell_delta",
        translation_key="cell_delta",
        value_fn=lambda p: p.cell_delta_mv,
        **_MV,
    ),
    PackSensorDescription(
        key="cell_max_index",
        translation_key="cell_max_index",
        value_fn=lambda p: p.cell_max_index,
    ),
    PackSensorDescription(
        key="serial_number",
        translation_key="serial_number",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda p: p.serial,
    ),
    PackSensorDescription(
        key="status_raw",
        translation_key="status_raw",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda p: p.status_raw.hex() if p.status_raw else None,
    ),
    *(
        PackSensorDescription(
            key=f"temperature_{i + 1}",
            translation_key="temperature_experimental",
            translation_placeholders={"sensor": str(i + 1)},
            device_class=SensorDeviceClass.TEMPERATURE,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            value_fn=_temp_fn(i),
        )
        for i in range(3)
    ),
)


@dataclass(frozen=True, kw_only=True)
class SystemSensorDescription(SensorEntityDescription):
    """System sensor with a value function."""

    value_fn: Callable[[UhomeBmsHub], Any]
    needs_fresh: bool = True


def _master_summary(hub: UhomeBmsHub) -> protocol.Summary | None:
    master = hub.packs.get(protocol.MASTER_ADDRESS)
    return master.summary if master else None


def _version(hub: UhomeBmsHub, command: int) -> str | None:
    master = hub.packs.get(protocol.MASTER_ADDRESS)
    return master.versions.get(command) if master else None


def _location(hub: UhomeBmsHub, which: str) -> str | None:
    summary = _master_summary(hub)
    if summary is None:
        return None
    if which == "max":
        return f"pack #{summary.max_cell_pack}, cell {summary.max_cell_index}"
    return f"pack #{summary.min_cell_pack}, cell {summary.min_cell_index}"


def _system_sum(hub: UhomeBmsHub, attr: str) -> float | None:
    """Sum of a summary value over all packs (None until every pack reported)."""
    summaries = [pack.summary for pack in hub.packs.values()]
    if not summaries or any(s is None for s in summaries):
        return None
    return round(sum(getattr(s, attr) for s in summaries), 1)


def _system_delta(hub: UhomeBmsHub) -> int | None:
    summary = _master_summary(hub)
    if summary is None or summary.max_cell_mv is None or summary.min_cell_mv is None:
        return None
    return summary.max_cell_mv - summary.min_cell_mv


SYSTEM_SENSORS: tuple[SystemSensorDescription, ...] = (
    SystemSensorDescription(
        key="system_soc",
        translation_key="system_soc",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda hub: (s.soc if (s := _master_summary(hub)) else None),
    ),
    SystemSensorDescription(
        key="system_current",
        translation_key="system_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda hub: _system_sum(hub, "current"),
    ),
    SystemSensorDescription(
        key="system_power",
        translation_key="system_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda hub: _system_sum(hub, "power"),
    ),
    SystemSensorDescription(
        key="system_cell_max",
        translation_key="system_cell_max",
        value_fn=lambda hub: (s.max_cell_mv if (s := _master_summary(hub)) else None),
        **_MV,
    ),
    SystemSensorDescription(
        key="system_cell_min",
        translation_key="system_cell_min",
        value_fn=lambda hub: (s.min_cell_mv if (s := _master_summary(hub)) else None),
        **_MV,
    ),
    SystemSensorDescription(
        key="system_cell_delta",
        translation_key="system_cell_delta",
        value_fn=_system_delta,
        **_MV,
    ),
    SystemSensorDescription(
        key="system_cell_max_location",
        translation_key="system_cell_max_location",
        value_fn=lambda hub: _location(hub, "max"),
    ),
    SystemSensorDescription(
        key="system_cell_min_location",
        translation_key="system_cell_min_location",
        value_fn=lambda hub: _location(hub, "min"),
    ),
    SystemSensorDescription(
        key="bms_version",
        translation_key="bms_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_fresh=False,
        value_fn=lambda hub: _version(hub, protocol.CMD_BMS_VERSION),
    ),
    SystemSensorDescription(
        key="product_version",
        translation_key="product_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_fresh=False,
        value_fn=lambda hub: _version(hub, protocol.CMD_PRODUCT_VERSION),
    ),
    SystemSensorDescription(
        key="last_frame",
        translation_key="last_frame",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_fresh=False,
        value_fn=lambda hub: hub.stats.last_frame,
    ),
    SystemSensorDescription(
        key="frames_received",
        translation_key="frames_received",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_fresh=False,
        value_fn=lambda hub: hub.stats.frames,
    ),
    SystemSensorDescription(
        key="invalid_frames",
        translation_key="invalid_frames",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        needs_fresh=False,
        value_fn=lambda hub: hub.stats.invalid_frames,
    ),
    SystemSensorDescription(
        key="decoder_check",
        translation_key="decoder_check",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=0,
        needs_fresh=False,
        value_fn=lambda hub: (
            round(hub.stats.key_ratio * 100, 1) if hub.stats.key_ratio is not None else None
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UhomeBmsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up system sensors now and pack sensors when packs appear."""
    hub = entry.runtime_data
    async_add_entities(UhomeBmsSystemSensor(hub, d) for d in SYSTEM_SENSORS)

    added: set[tuple[int, str]] = set()

    @callback
    def _add_pack(address: int) -> None:
        pack = hub.packs.get(address)
        if pack is None or (address, pack.serial) in added:
            return
        added.add((address, pack.serial))
        async_add_entities(UhomeBmsPackSensor(hub, address, d) for d in PACK_SENSORS)

    cells_added: dict[tuple[int, str], int] = {}

    @callback
    def _add_cells(address: int) -> None:
        pack = hub.packs.get(address)
        if pack is None:
            return
        key = (address, pack.serial)
        have = cells_added.get(key, 0)
        if pack.cell_count <= have:
            return
        cells_added[key] = pack.cell_count
        async_add_entities(
            UhomeBmsPackSensor(hub, address, cell_description(i))
            for i in range(have, pack.cell_count)
        )

    for address in list(hub.packs):
        _add_pack(address)
        _add_cells(address)
    entry.async_on_unload(
        async_dispatcher_connect(hass, signal_new_pack(entry.entry_id), _add_pack)
    )
    entry.async_on_unload(
        async_dispatcher_connect(hass, signal_new_cells(entry.entry_id), _add_cells)
    )


class UhomeBmsSystemSensor(UhomeBmsEntity, SensorEntity):
    """Sensor on the system device."""

    entity_description: SystemSensorDescription

    def __init__(self, hub: UhomeBmsHub, description: SystemSensorDescription) -> None:
        """Initialize."""
        super().__init__(hub)
        self.entity_description = description
        self._attr_unique_id = f"{hub.entry_id}_{description.key}"
        self._attr_device_info = system_device_info(hub)

    @property
    def available(self) -> bool:
        """Unavailable when the stream is stale (except diagnostics)."""
        return not self.entity_description.needs_fresh or self.hub.data_fresh

    @property
    def native_value(self) -> Any:
        """Current value."""
        return self.entity_description.value_fn(self.hub)


class UhomeBmsPackSensor(UhomeBmsPackEntity, SensorEntity):
    """Sensor on a pack device."""

    entity_description: PackSensorDescription

    def __init__(
        self, hub: UhomeBmsHub, address: int, description: PackSensorDescription
    ) -> None:
        """Initialize."""
        super().__init__(hub, address)
        self.entity_description = description
        self._attr_unique_id = f"{hub.entry_id}_{self.serial}_{description.key}"
        if description.translation_placeholders:
            self._attr_translation_placeholders = dict(
                description.translation_placeholders
            )

    @property
    def native_value(self) -> Any:
        """Current value."""
        pack = self.pack
        return self.entity_description.value_fn(pack) if pack else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Pack address on the summary sensors."""
        if self.entity_description.key != "soc":
            return None
        return {"pack_address": pack_label(self.address)}
