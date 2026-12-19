"""Home Assistant level tests (need pytest-homeassistant-custom-component)."""

from __future__ import annotations

import asyncio
import gzip
import json
from pathlib import Path
import socket
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.uhome_bms import async_remove_config_entry_device, protocol
from custom_components.uhome_bms.const import (
    CONF_CAPTURE_DIR,
    CONF_PORT,
    CONF_SOURCE_IP,
    DOMAIN,
)

FIXTURE = Path(__file__).parent / "fixtures" / "capture_anonymized.bin"
CHILD_DEVICES = hasattr(dr, "ChildDeviceInfo")


def _all_devices(hass: HomeAssistant, entry_id: str) -> list:
    registry = dr.async_get(hass)
    devices = list(dr.async_entries_for_config_entry(registry, entry_id))
    if CHILD_DEVICES:
        devices += dr.async_child_entries_for_config_entry(registry, entry_id)
    return devices


def _parent_id(device) -> str | None:
    return getattr(device, "parent_device_id", None) or getattr(device, "via_device_id", None)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_config_flow_requires_ack(hass: HomeAssistant) -> None:
    with patch("custom_components.uhome_bms.async_setup_entry", return_value=True):
        await _run_config_flow(hass)


async def _run_config_flow(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PORT: 18899, "acknowledge_risk": False}
    )
    assert result["errors"] == {"acknowledge_risk": "must_acknowledge"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PORT: 18899, CONF_SOURCE_IP: "nope", "acknowledge_risk": True},
    )
    assert result["errors"] == {CONF_SOURCE_IP: "invalid_ip"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PORT: 18899, CONF_SOURCE_IP: "192.168.30.110", "acknowledge_risk": True},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_PORT: 18899, CONF_SOURCE_IP: "192.168.30.110"}


@pytest.mark.usefixtures("socket_enabled")
async def test_stream_to_entities_and_capture(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    port = _free_port()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PORT: port, CONF_SOURCE_IP: None},
        options={CONF_CAPTURE_DIR: str(tmp_path)},
        unique_id=f"port_{port}",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        DOMAIN, "start_capture", {"duration_hours": 1}, blocking=True
    )
    capture_switch = next(
        e.entity_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.unique_id.endswith("_raw_capture")
    )
    assert hass.states.get(capture_switch).state == "on"

    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(FIXTURE.read_bytes())
    await writer.drain()
    for _ in range(50):
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        if len(entry.runtime_data.packs) == 4 and entry.runtime_data.stats.frames >= 238:
            break

    registry = er.async_get(hass)
    entities = {
        e.unique_id: e.entity_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    hub = entry.runtime_data
    serial_01 = hub.packs[0x01].serial
    spread = hass.states.get(entities[f"{entry.entry_id}_{serial_01}_cell_delta"])
    assert int(float(spread.state)) > 100
    cell10 = hass.states.get(entities[f"{entry.entry_id}_{serial_01}_cell_10"])
    assert 3400 < float(cell10.state) < 3500
    voltage = hass.states.get(entities[f"{entry.entry_id}_{serial_01}_voltage"])
    assert float(voltage.state) == pytest.approx(50.2, abs=0.15)
    assert f"{entry.entry_id}_{serial_01}_cell_15" in entities
    assert f"{entry.entry_id}_{serial_01}_cell_16" not in entities
    assert hub.stats.invalid_frames == 0
    assert hub.stats.key_ratio == 1.0
    total = hass.states.get(entities[f"{entry.entry_id}_system_current"])
    assert total.state not in ("unknown", "unavailable")
    soc = hass.states.get(entities[f"{entry.entry_id}_system_soc"])
    assert soc.state == "56.8"
    assert hass.states.get(entities[f"{entry.entry_id}_{serial_01}_soc"]).state == "56.0"
    location = hass.states.get(entities[f"{entry.entry_id}_system_cell_max_location"])
    assert location.state == "pack #2, cell 10"
    all_devices = _all_devices(hass, entry.entry_id)
    system = next(
        d for d in all_devices if (DOMAIN, f"{entry.entry_id}_system") in d.identifiers
    )
    packs = [d for d in all_devices if d.id != system.id]
    assert len(packs) == 4
    assert all(_parent_id(d) == system.id for d in packs)
    if CHILD_DEVICES:
        assert {d.name for d in packs} == {"Pack A0 (master)", "Pack 01", "Pack 02", "Pack 03"}
    connected = hass.states.get(entities[f"{entry.entry_id}_stream_connected"])
    assert connected.state == "on"

    writer.close()
    await writer.wait_closed()
    await hass.services.async_call(DOMAIN, "stop_capture", {}, blocking=True)
    assert hass.states.get(capture_switch).state == "off"

    files = list(tmp_path.glob("capture-*.jsonl.gz"))
    assert len(files) == 1
    with gzip.open(files[0], "rt") as fh:
        raw = b"".join(bytes.fromhex(json.loads(line)["hex"]) for line in fh)
    assert raw == FIXTURE.read_bytes()

    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
async def test_source_ip_filter(hass: HomeAssistant) -> None:
    port = _free_port()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_PORT: port, CONF_SOURCE_IP: "10.99.99.99"},
        unique_id=f"port_{port}",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(FIXTURE.read_bytes())
    await writer.drain()
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    assert entry.runtime_data.stats.rejected_connections == 1
    assert entry.runtime_data.packs == {}
    writer.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
async def test_unload_with_open_connection(hass: HomeAssistant) -> None:
    port = _free_port()
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_PORT: port, CONF_SOURCE_IP: None}, unique_id=f"port_{port}"
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(FIXTURE.read_bytes()[:500])
    await writer.drain()
    await asyncio.sleep(0.1)
    assert entry.runtime_data.connected
    async with asyncio.timeout(5):
        assert await hass.config_entries.async_unload(entry.entry_id)
    writer.close()


def _ghost_frame(serial: str = "GHOSTPACK0000000XYZ", address: int = 0x03) -> bytes:
    frame = protocol.Frame(
        command=0x1000,
        serial=serial,
        address=address,
        sequence=1,
        seed=0x291E5717,
        payload=protocol.xor_payload(bytes.fromhex("01f6" "7fff" "0038" "00" "0d16" "0d10" "01010101" "00" * 14), 0x291E5717),
    )
    body = protocol.build_body(frame)
    return b"\x5e" + protocol.escape(body) + b"\x7e"


@pytest.mark.usefixtures("socket_enabled")
async def test_single_odd_frame_creates_no_ghost_pack(hass: HomeAssistant) -> None:
    port = _free_port()
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_PORT: port, CONF_SOURCE_IP: None}, unique_id=f"port_{port}"
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    data = FIXTURE.read_bytes()
    half = data.index(b"\x7e", len(data) // 2) + 1
    corrupted = '1415B12S\r"\r#\r!\r%184'
    odd = _ghost_frame() * 5 + _ghost_frame(corrupted) * 3
    writer.write(data[:half] + odd + data[half:])
    await writer.drain()
    hub = entry.runtime_data
    for _ in range(50):
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        if hub.stats.frames >= 238 + 8:
            break
    assert len(hub.packs) == 4
    assert all(not p.serial.startswith("GHOST") for p in hub.packs.values())
    assert hub.stats.ignored_frames >= 1
    assert hub._list_candidate  # master list seen before the odd frames
    assert hub.stats.unexpected_serials["GHOS***********0XYZ"] == 5
    assert hub.stats.unexpected_serials["1415***********%184"] == 3

    devices = _all_devices(hass, entry.entry_id)
    assert len(devices) == 5  # system + 4 packs
    for device in devices:
        assert not await async_remove_config_entry_device(hass, entry, device)

    stale = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_OLDPACK000000000001")},
        name="Uhome BMS pack 03",
    )
    assert await async_remove_config_entry_device(hass, entry, stale)

    writer.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
async def test_stale_devices_are_removed(hass: HomeAssistant) -> None:
    port = _free_port()
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_PORT: port, CONF_SOURCE_IP: None}, unique_id=f"port_{port}"
    )
    entry.add_to_hass(hass)
    devices = dr.async_get(hass)
    entities = er.async_get(hass)

    def _make(serial: str) -> str:
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"{entry.entry_id}_{serial}")},
            name="Uhome BMS pack 03",
        )
        entities.async_get_or_create(
            "sensor", DOMAIN, f"{entry.entry_id}_{serial}_soc",
            config_entry=entry, device_id=device.id,
        )
        return device.id

    malformed = _make('1415B12S\r"\r#\r!\r%184')
    unlisted = _make("OLDPACK000000000001")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert devices.async_get(malformed) is None  # removed at startup
    assert devices.async_get(unlisted) is not None  # kept until the master list

    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(FIXTURE.read_bytes())
    await writer.drain()
    for _ in range(50):
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        if entry.runtime_data.known_serials:
            break
    await hass.async_block_till_done()
    assert devices.async_get(unlisted) is None
    assert entities.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_OLDPACK000000000001_soc") is None
    remaining = _all_devices(hass, entry.entry_id)
    assert len(remaining) == 5  # system + 4 live packs
    writer.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
async def test_dashboard_card_uses_real_entity_ids(hass: HomeAssistant) -> None:
    port = _free_port()
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_PORT: port, CONF_SOURCE_IP: None}, unique_id=f"port_{port}"
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(FIXTURE.read_bytes())
    await writer.drain()
    hub = entry.runtime_data
    for _ in range(50):
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        if len(hub.packs) == 4 and all(p.cell_count for p in hub.packs.values()):
            break
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    serial_01 = hub.packs[0x01].serial
    old = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{serial_01}_cell_10")
    registry.async_update_entity(old, new_entity_id="sensor.zolder_uhome_bms_pack_01_cell_10")
    await hass.async_block_till_done()

    result = await hass.services.async_call(
        DOMAIN, "dashboard_card", {"language": "nl"}, blocking=True, return_response=True
    )
    card = result["card"]
    assert card["type"] == "vertical-stack"
    titles = [c.get("title") for c in card["cards"]]
    assert titles[:5] == [
        "Batterijcellen (alle packs)", "Pack A0", "Pack 01", "Pack 02", "Pack 03"
    ]
    pack01 = card["cards"][2]["entities"]
    assert len(pack01) == 5 + 15
    assert {"entity": "sensor.zolder_uhome_bms_pack_01_cell_10", "name": "10"} in pack01
    for sub in card["cards"]:
        for item in sub["entities"]:
            assert hass.states.get(item["entity"]) is not None, item
    assert "sensor.zolder_uhome_bms_pack_01_cell_10" in result["yaml"]
    writer.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.skipif(not CHILD_DEVICES, reason="child devices need HA 2026.9+")
@pytest.mark.usefixtures("socket_enabled")
async def test_existing_pack_device_becomes_child(hass: HomeAssistant) -> None:
    """A pack device from an older version is converted in place."""
    port = _free_port()
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_PORT: port, CONF_SOURCE_IP: None}, unique_id=f"port_{port}"
    )
    entry.add_to_hass(hass)
    frames = protocol.FrameParser().feed(FIXTURE.read_bytes())
    serial_01 = next(f.serial for f in frames if f.address == 0x01)
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    system = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_system")},
        name="Uhome BMS",
    )
    old = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_{serial_01}")},
        name="Uhome BMS pack 01",
        via_device_id=system.id,
    )
    cell = entities.async_get_or_create(
        "sensor", DOMAIN, f"{entry.entry_id}_{serial_01}_cell_10",
        config_entry=entry, device_id=old.id, suggested_object_id="zolder_uhome_bms_pack_01_cell_10",
    )
    # Simulate the restart after an update: devices from the old run are not live.
    devices.async_config_entry_unloaded(entry.entry_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(FIXTURE.read_bytes())
    await writer.drain()
    for _ in range(50):
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        if hass.states.get(cell.entity_id) is not None:
            break
    children = dr.async_child_entries_for_config_entry(devices, entry.entry_id)
    child = next(c for c in children if (DOMAIN, f"{entry.entry_id}_{serial_01}") in c.identifiers)
    assert child.id == old.id  # same device id: entities and history are kept
    assert child.parent_device_id == system.id
    assert entities.async_get(cell.entity_id).device_id == old.id
    assert hass.states.get(cell.entity_id) is not None
    writer.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


def _serial_list_frame(master_serial: str, serials: list[str]) -> bytes:
    plain = bytes([len(serials)]) + b"".join(s.encode("ascii") for s in serials)
    frame = protocol.Frame(
        command=0x1032,
        serial=master_serial,
        address=protocol.MASTER_ADDRESS,
        sequence=1,
        seed=0x291E5717,
        payload=protocol.xor_payload(plain, 0x291E5717),
    )
    return b"\x5e" + protocol.escape(protocol.build_body(frame)) + b"\x7e"


@pytest.mark.usefixtures("socket_enabled")
async def test_corrupted_serial_list_removes_no_pack(hass: HomeAssistant) -> None:
    """A shifted 0x1032 list must not delete a live pack (seen 18-12-2026)."""
    port = _free_port()
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_PORT: port, CONF_SOURCE_IP: None}, unique_id=f"port_{port}"
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(FIXTURE.read_bytes())
    await writer.drain()
    hub = entry.runtime_data
    for _ in range(50):
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        if hub.stats.frames >= 238:
            break
    await hass.async_block_till_done()
    real = set(hub.known_serials)
    assert len(real) == 4
    assert len(_all_devices(hass, entry.entry_id)) == 5
    master = hub.packs[protocol.MASTER_ADDRESS].serial
    serial_02 = hub.packs[0x02].serial
    others = sorted(real - {serial_02})

    async def send(data: bytes) -> None:
        frames = hub.stats.frames
        writer.write(data)
        await writer.drain()
        for _ in range(50):
            await asyncio.sleep(0.02)
            await hass.async_block_till_done()
            if hub.stats.frames > frames:
                break

    # One CRC-valid list with pack 02's serial shifted: ignored.
    shifted = (serial_02[7:] + serial_02[:7])[:19]
    assert protocol.valid_serial(shifted)
    await send(_serial_list_frame(master, [*others, shifted]))
    assert hub.known_serials == real
    assert len(_all_devices(hass, entry.entry_id)) == 5

    # Even a confirmed list never removes a pack that is sending data.
    for _ in range(3):
        await send(_serial_list_frame(master, [*others, shifted]))
    assert hub.known_serials == {*others, shifted}
    serials = {
        ident.split("_", 1)[1]
        for device in _all_devices(hass, entry.entry_id)
        for domain, ident in device.identifiers
        if domain == DOMAIN
    }
    assert serial_02 in serials
    assert len(_all_devices(hass, entry.entry_id)) == 5
    writer.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
