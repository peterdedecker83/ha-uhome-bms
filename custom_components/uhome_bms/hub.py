"""TCP listener + decoded state for one config entry.

The USR-WIFI232 module's Socket B works as a TCP *client*: the module
connects to us. We only ever read from the socket. There is deliberately
no code path that writes to it, so nothing can reach the BMS.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from pathlib import Path
import time

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import protocol
from .capture import RawCaptureWriter
from .const import (
    CONF_CAPTURE_DIR,
    CONF_DEFAULT_CAPTURE_HOURS,
    CONF_PORT,
    CONF_RETENTION_DAYS,
    CONF_SOURCE_IP,
    CONFIG_CAPTURE_SUBDIR,
    DEFAULT_CAPTURE_HOURS,
    DEFAULT_RETENTION_DAYS,
    DOMAIN,
    KEY_OK_RATIO,
    MAX_CAPTURE_HOURS,
    PACK_ACCEPT_FRAMES,
    PACK_ACCEPT_WINDOW,
    SERIAL_LIST_CONFIRMATIONS,
    SHARE_CAPTURE_DIR,
    STALE_AFTER_SECONDS,
    signal_new_cells,
    signal_new_pack,
    signal_update,
)

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1


@dataclass
class HubStats:
    """Counters exposed as diagnostic entities."""

    connections: int = 0
    rejected_connections: int = 0
    bytes_received: int = 0
    frames: int = 0
    invalid_frames: int = 0
    last_frame: datetime | None = None
    key_ratio: float | None = None
    key_warned: bool = False
    frame_types: dict[str, int] = field(default_factory=dict)
    ignored_frames: int = 0
    unexpected_serials: dict[str, int] = field(default_factory=dict)


class UhomeBmsHub:
    """Owns the TCP server, the decoder state and the raw capture."""

    def __init__(self, hass: HomeAssistant, entry_id: str, data: dict, options: dict) -> None:
        """Initialize the hub."""
        self.hass = hass
        self.entry_id = entry_id
        self.port: int = data[CONF_PORT]
        self.source_ip: str | None = data.get(CONF_SOURCE_IP) or None
        self.options = options
        self.packs: dict[int, protocol.PackState] = {}
        # Serials listed by the master (0x1032) and frame counts of packs that
        # are not accepted yet, keyed by (address, serial).
        self.known_serials: set[str] = set()
        self._list_candidate: frozenset[str] | None = None
        self._list_seen = 0
        self._candidates: dict[tuple[int, str], tuple[int, float]] = {}
        self.stats = HubStats()
        self.active_peers: set[str] = set()
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task] = set()
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")
        self.capture_until: datetime | None = None
        self._capture: RawCaptureWriter | None = None
        self.capture_dir: Path | None = None
        self._capture_timer = None
        self._stale_timer = None

    # ------------------------------------------------------------------ setup
    async def async_start(self) -> None:
        """Start listening and resume a capture that survived a restart."""
        self.capture_dir = await self.hass.async_add_executor_job(
            self._resolve_capture_dir
        )
        self._server = await asyncio.start_server(
            self._handle_client, host="0.0.0.0", port=self.port  # noqa: S104
        )
        _LOGGER.info("Listening for the BMS stream on TCP port %s (read-only)", self.port)
        stored = await self._store.async_load() or {}
        until = dt_util.parse_datetime(stored.get("capture_until") or "")
        if until and until > dt_util.utcnow():
            await self._async_start_capture_until(until, persist=False)

    async def async_stop(self) -> None:
        """Stop the server, close clients and stop the capture."""
        server, self._server = self._server, None
        if server is not None:
            server.close()
        # Close client connections first: since Python 3.12 wait_closed()
        # waits until every connection handler has finished.
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if server is not None:
            await server.wait_closed()
        await self._async_stop_writer()
        if self._stale_timer:
            self._stale_timer()
            self._stale_timer = None

    # --------------------------------------------------------------- receive
    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = (writer.get_extra_info("peername") or ("?", 0))[0]
        if self.source_ip and peer != self.source_ip:
            self.stats.rejected_connections += 1
            _LOGGER.warning("Rejected connection from %s (expected %s)", peer, self.source_ip)
            writer.close()
            return
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self.stats.connections += 1
        self.active_peers.add(peer)
        _LOGGER.info("BMS stream connected from %s", peer)
        parser = protocol.FrameParser()
        self._notify()
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                self.stats.bytes_received += len(data)
                if self._capture is not None:
                    self._capture.write(peer, data)
                before = parser.bad_frames
                for frame in parser.feed(data):
                    self._process_frame(frame)
                if parser.bad_frames != before:
                    self.stats.invalid_frames += parser.bad_frames - before
                    _LOGGER.debug("Dropped %s frame(s) failing length/CRC check",
                                  parser.bad_frames - before)
        except (ConnectionError, asyncio.IncompleteReadError) as err:
            _LOGGER.debug("Connection from %s ended: %s", peer, err)
        finally:
            self.active_peers.discard(peer)
            writer.close()
            if task is not None:
                self._tasks.discard(task)
            _LOGGER.info("BMS stream from %s disconnected", peer)
            self._notify()

    @callback
    def _process_frame(self, frame: protocol.Frame) -> None:
        self.stats.frames += 1
        self.stats.last_frame = dt_util.utcnow()
        key = f"{frame.msg_class:02x}/{frame.msg_type:02x}"
        self.stats.frame_types[key] = self.stats.frame_types.get(key, 0) + 1
        if frame.msg_type == protocol.TYPE_SERIALS and frame.address != protocol.MASTER_ADDRESS:
            ratio = protocol.serial_match_ratio(frame)
            if ratio is not None:
                self.stats.key_ratio = ratio
                if ratio < KEY_OK_RATIO and not self.stats.key_warned:
                    self.stats.key_warned = True
                    _LOGGER.warning(
                        "Decoder self-check failed (serial match %.0f%%): the "
                        "payload obfuscation of this firmware probably differs. "
                        "Values may be wrong; please open an issue with an "
                        "anonymized raw capture",
                        ratio * 100,
                    )
        if frame.msg_type == protocol.TYPE_SERIALS and frame.address == protocol.MASTER_ADDRESS:
            self._handle_serial_list(protocol.decode_serials(frame.plain))
        if not self._accept_pack(frame):
            return
        known = self.packs.get(frame.address)
        is_new = known is None or known.serial != frame.serial
        cells_before = 0 if is_new or known is None else known.cell_count
        pack = protocol.apply_frame(self.packs, frame)
        if pack is None:
            return
        if is_new:
            async_dispatcher_send(self.hass, signal_new_pack(self.entry_id), pack.address)
        if pack.cell_count != cells_before:
            async_dispatcher_send(self.hass, signal_new_cells(self.entry_id), pack.address)
        self._schedule_stale()
        self._notify()

    @callback
    def _handle_serial_list(self, listed: list[str]) -> None:
        """Adopt the master's serial list once it is confirmed.

        The BMS occasionally sends a CRC-valid 0x1032 frame whose serials are
        shifted (e.g. 'LDOPGA12024...'). They still look like serials, so a
        list is only trusted after SERIAL_LIST_CONFIRMATIONS identical lists
        in a row.
        """
        if (
            not listed
            or len(set(listed)) != len(listed)
            or not all(protocol.valid_serial(x) for x in listed)
        ):
            return
        candidate = frozenset(listed)
        if candidate == self._list_candidate:
            self._list_seen += 1
        else:
            self._list_candidate = candidate
            self._list_seen = 1
        if self._list_seen < SERIAL_LIST_CONFIRMATIONS or candidate == self.known_serials:
            return
        if self.known_serials:
            _LOGGER.info(
                "Master serial list changed: %s",
                ", ".join(sorted(protocol.mask_serial(x) for x in candidate)),
            )
        self.known_serials = set(candidate)
        self.async_remove_stale_devices()

    @callback
    def _accept_pack(self, frame: protocol.Frame) -> bool:
        """Only let frames through for packs that are known to be real.

        - The serial must look like a serial (19 x [0-9A-Z]). The BMS
          occasionally sends a CRC-valid frame whose serial field is
          overwritten with other data; those frames are dropped entirely.
        - Once the master has listed the pack serials (0x1032), only those
          serials are accepted (the first list provisionally, until a list is
          confirmed).
        - Before that, a pack is accepted after PACK_ACCEPT_FRAMES frames
          with the same address and serial within PACK_ACCEPT_WINDOW s.
        """
        if frame.command == protocol.CMD_LINK_TEST:
            return True
        if not protocol.valid_serial(frame.serial):
            self._ignore(frame, "malformed serial")
            return False
        current = self.packs.get(frame.address)
        if current is not None and current.serial == frame.serial:
            return True
        # Until a list is confirmed, the first list seen is used for accepting
        # frames (not for removing devices).
        listed = self.known_serials or self._list_candidate
        if listed:
            if frame.serial in listed:
                return True
            self._ignore(frame, "serial not listed by the master")
            return False
        key = (frame.address, frame.serial)
        now = time.monotonic()
        count, first = self._candidates.get(key, (0, now))
        if now - first > PACK_ACCEPT_WINDOW:
            count, first = 0, now
        count += 1
        if count >= PACK_ACCEPT_FRAMES:
            self._candidates.pop(key, None)
            return True
        if len(self._candidates) > 64:  # bound memory on garbage input
            self._candidates.clear()
        self._candidates[key] = (count, first)
        self.stats.ignored_frames += 1
        return False

    @callback
    def async_remove_stale_devices(self) -> int:
        """Remove pack devices of this entry that are not real packs.

        A pack device is stale when its serial is malformed (ghost from an
        older version) or, once the master listed the serials, not in that
        list. The system device and packs that are currently sending data are
        never touched. Returns the number removed.
        """
        active = {pack.serial for pack in self.packs.values()}
        registry = dr.async_get(self.hass)
        prefix = f"{self.entry_id}_"
        removed = 0
        devices = list(dr.async_entries_for_config_entry(registry, self.entry_id))
        # Packs are child devices on HA 2026.9+.
        if (children := getattr(dr, "async_child_entries_for_config_entry", None)) is not None:
            devices += children(registry, self.entry_id)
        for device in devices:
            serials = [
                ident[len(prefix):]
                for domain, ident in device.identifiers
                if domain == DOMAIN and ident.startswith(prefix) and ident != f"{prefix}system"
            ]
            if not serials:
                continue
            serial = serials[0]
            if serial in active:
                continue
            stale = not protocol.valid_serial(serial) or (
                bool(self.known_serials) and serial not in self.known_serials
            )
            if stale:
                registry.async_remove_device(device.id)
                removed += 1
                _LOGGER.info(
                    "Removed stale pack device %s (serial %s)",
                    device.name,
                    protocol.mask_serial(serial),
                )
        return removed

    @callback
    def _ignore(self, frame: protocol.Frame, reason: str) -> None:
        self.stats.ignored_frames += 1
        masked = protocol.mask_serial(frame.serial)
        seen = self.stats.unexpected_serials.get(masked, 0)
        self.stats.unexpected_serials[masked] = seen + 1
        if not seen:
            _LOGGER.warning(
                "Ignoring frame on pack address %02X with serial %s (%s)",
                frame.address,
                masked,
                reason,
            )

    @callback
    def _notify(self) -> None:
        async_dispatcher_send(self.hass, signal_update(self.entry_id))

    @callback
    def _schedule_stale(self) -> None:
        if self._stale_timer:
            self._stale_timer()
        self._stale_timer = async_call_later(
            self.hass, STALE_AFTER_SECONDS, self._stale_fired
        )

    @callback
    def _stale_fired(self, _now: datetime) -> None:
        self._stale_timer = None
        self._notify()

    @property
    def data_fresh(self) -> bool:
        """True if a frame arrived recently."""
        last = self.stats.last_frame
        return last is not None and dt_util.utcnow() - last < timedelta(
            seconds=STALE_AFTER_SECONDS
        )

    @property
    def connected(self) -> bool:
        """True while the module holds a connection."""
        return bool(self.active_peers)

    # ---------------------------------------------------------------- capture
    def _resolve_capture_dir(self) -> Path:
        """Configured directory, or /share if present, else the config dir.

        Runs in the executor (filesystem access).
        """
        configured = self.options.get(CONF_CAPTURE_DIR)
        if configured:
            return Path(configured)
        if Path("/share").is_dir():
            return Path(SHARE_CAPTURE_DIR)
        return Path(self.hass.config.path(CONFIG_CAPTURE_SUBDIR))

    @property
    def capture_active(self) -> bool:
        """True while a raw capture is running."""
        return self._capture is not None and self.capture_until is not None

    @property
    def default_capture_hours(self) -> float:
        """Duration used by the switch."""
        return float(self.options.get(CONF_DEFAULT_CAPTURE_HOURS, DEFAULT_CAPTURE_HOURS))

    async def async_start_capture(self, hours: float | None = None) -> None:
        """Start (or extend) a raw capture for the given number of hours."""
        hours = min(float(hours or self.default_capture_hours), MAX_CAPTURE_HOURS)
        until = dt_util.utcnow() + timedelta(hours=hours)
        await self._async_start_capture_until(until, persist=True)

    async def _async_start_capture_until(self, until: datetime, persist: bool) -> None:
        if self._capture is None:
            retention = int(self.options.get(CONF_RETENTION_DAYS, DEFAULT_RETENTION_DAYS))
            assert self.capture_dir is not None
            self._capture = RawCaptureWriter(self.capture_dir, retention)
            self._capture.start()
        self.capture_until = until
        if self._capture_timer:
            self._capture_timer()
        delay = max((until - dt_util.utcnow()).total_seconds(), 1)
        self._capture_timer = async_call_later(self.hass, delay, self._capture_expired)
        if persist:
            await self._store.async_save({"capture_until": until.isoformat()})
        _LOGGER.info("Raw capture to %s active until %s", self.capture_dir, until)
        self._notify()

    @callback
    def _capture_expired(self, _now: datetime) -> None:
        self._capture_timer = None
        self.hass.async_create_task(self.async_stop_capture())

    async def async_stop_capture(self) -> None:
        """Stop the raw capture."""
        if self._capture_timer:
            self._capture_timer()
            self._capture_timer = None
        await self._async_stop_writer()
        self.capture_until = None
        await self._store.async_save({"capture_until": None})
        _LOGGER.info("Raw capture stopped")
        self._notify()

    async def async_flush_capture(self) -> None:
        """Write pending capture data (Home Assistant is stopping).

        The capture end time stays stored, so it resumes after the restart.
        """
        await self._async_stop_writer()

    async def _async_stop_writer(self) -> None:
        if self._capture is not None:
            writer = self._capture
            self._capture = None
            writer.stop()
            await self.hass.async_add_executor_job(writer.join)
