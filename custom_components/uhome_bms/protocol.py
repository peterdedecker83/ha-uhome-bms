"""Decoder for the Uhome / AOBOET BMS monitoring stream (reverse engineered).

This module has NO Home Assistant imports so it can be tested and reused
offline (see ``tools/decode_capture.py`` and ``tests/``).

Wire format (as forwarded by the USR-WIFI232 module, RS232 57600 8N1)::

    0x5E | body (escaped) | 0x7E

Escaping inside the body (verified with the CRC on every captured frame)::

    5D 01 -> 5E    5D 02 -> 5D    7D 01 -> 7E    7D 02 -> 7D

Unescaped body layout (offsets)::

    0..1   command      big-endian, e.g. 0x1000 summary, 0x1005 cells
    2..20  serial       19 ASCII characters, pack serial number
    21..22 version      02 01 on the USR-WIFI232 variant
    23..26 flags        last byte = pack address (0xA0 master, 0x01.. slaves)
    27..28 sequence     big-endian counter, +1 per frame
    29..32 seed         big-endian, seeds the payload keystream
    33..34 length       big-endian payload length
    35..   payload      XOR with keystream(seed)
    -2..-1 CRC-16/ARC   big-endian, over the unescaped body before the CRC

The keystream generator and the CRC algorithm come from localnodes.net
("Decoding the Uhome 5 kWh battery protocol for Home Assistant") and were
verified against our own capture (all frames pass the CRC). See CLAUDE.md.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from functools import lru_cache
import re
from statistics import median
import struct

FRAME_START = 0x5E
FRAME_END = 0x7E

CLASS_TELEMETRY = 0x10
CLASS_INFO = 0x30
CMD_LINK_TEST = 0x5001
CMD_BMS_VERSION = 0x3024  # e.g. "AB_16CELLS_2.1"
CMD_PRODUCT_VERSION = 0x3025  # e.g. "AIO_5.8_V157D_23042702"

TYPE_SUMMARY = 0x00
TYPE_STATUS = 0x01
TYPE_CELLS = 0x05
TYPE_TEMPS = 0x21
TYPE_SERIALS = 0x32

MASTER_ADDRESS = 0xA0
HEADER_LEN = 35
SERIAL_LEN = 19
MAX_CELLS = 32

# Plausibility limits for a summary frame. The BMS occasionally sends a
# CRC-valid frame with garbage in it (e.g. 357.5 V / +165 A, or SoC 0 for one
# frame); such frames are rejected or smoothed out (see PackState).
PACK_V_MIN, PACK_V_MAX = 30.0, 65.0
PACK_I_MAX = 200.0
FILTER_DEPTH = 3  # values are the median of the last 3 accepted frames

# Plausibility window for an LFP cell voltage in mV. Values outside are
# reported as None (decoder problem or sensor fault, never trust them).
CELL_MV_MIN = 2000
CELL_MV_MAX = 4000

_ESC_DECODE = {
    (0x5D, 0x01): 0x5E,
    (0x5D, 0x02): 0x5D,
    (0x7D, 0x01): 0x7E,
    (0x7D, 0x02): 0x7D,
}
_ESC_ENCODE = {value: bytes(key) for key, value in _ESC_DECODE.items()}


def unescape(data: bytes) -> bytes:
    """Remove the 5D/7D byte stuffing from a frame body."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        pair = (data[i], data[i + 1]) if i + 1 < n else None
        if pair in _ESC_DECODE:
            out.append(_ESC_DECODE[pair])
            i += 2
        else:
            out.append(data[i])
            i += 1
    return bytes(out)


def escape(data: bytes) -> bytes:
    """Inverse of :func:`unescape`."""
    out = bytearray()
    for byte in data:
        out += _ESC_ENCODE.get(byte, bytes((byte,)))
    return bytes(out)


def crc16_arc(data: bytes) -> int:
    """CRC-16/ARC (poly 0xA001 reflected, init 0)."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


@lru_cache(maxsize=16)
def keystream(seed: int, length: int) -> bytes:
    """Payload keystream for a seed (same operation encodes and decodes)."""
    state = seed or 1
    out = bytearray()
    for _ in range(length):
        state %= 689854231
        state = (state * 340100002 + 778321986) & 0xFFFFFFFF
        out.append((state >> 20) & 0xFF)
    return bytes(out)


def xor_payload(payload: bytes, seed: int) -> bytes:
    """Deobfuscate (or obfuscate) a payload."""
    return bytes(a ^ b for a, b in zip(payload, keystream(seed, len(payload)), strict=True))


@dataclass(slots=True)
class Frame:
    """One unescaped, CRC-checked frame."""

    command: int
    serial: str
    address: int
    sequence: int
    seed: int
    payload: bytes  # still obfuscated

    @property
    def msg_class(self) -> int:
        """High byte of the command (0x10 telemetry, 0x50 link test)."""
        return self.command >> 8

    @property
    def msg_type(self) -> int:
        """Low byte of the command."""
        return self.command & 0xFF

    @property
    def plain(self) -> bytes:
        """Deobfuscated payload."""
        return xor_payload(self.payload, self.seed)


def parse_body(body: bytes) -> Frame | None:
    """Parse one unescaped frame body (without 0x5E/0x7E). None if invalid."""
    if len(body) < HEADER_LEN + 2:
        return None
    length = struct.unpack(">H", body[33:35])[0]
    if HEADER_LEN + length + 2 != len(body):
        return None
    if crc16_arc(body[:-2]) != struct.unpack(">H", body[-2:])[0]:
        return None
    return Frame(
        command=struct.unpack(">H", body[0:2])[0],
        serial=body[2 : 2 + SERIAL_LEN].decode("ascii", errors="replace"),
        address=body[26],
        sequence=struct.unpack(">H", body[27:29])[0],
        seed=struct.unpack(">I", body[29:33])[0],
        payload=body[HEADER_LEN : HEADER_LEN + length],
    )


def build_body(frame: Frame) -> bytes:
    """Serialize a frame body including CRC (used for test fixtures)."""
    header = bytearray(HEADER_LEN)
    header[0:2] = struct.pack(">H", frame.command)
    header[2:21] = frame.serial.encode("ascii")
    header[21:23] = b"\x02\x01"
    header[23:26] = b"\xff\xff\xff"
    header[26] = frame.address
    header[27:29] = struct.pack(">H", frame.sequence)
    header[29:33] = struct.pack(">I", frame.seed)
    header[33:35] = struct.pack(">H", len(frame.payload))
    body = bytes(header) + frame.payload
    return body + struct.pack(">H", crc16_arc(body))


@dataclass
class FrameParser:
    """Stateful splitter: feed raw TCP chunks, get complete valid frames back."""

    max_buffer: int = 65536
    _buf: bytearray = field(default_factory=bytearray)
    bad_frames: int = 0

    def feed(self, data: bytes) -> list[Frame]:
        """Add received bytes and return all complete, valid frames."""
        self._buf += data
        frames: list[Frame] = []
        while True:
            start = self._buf.find(FRAME_START)
            if start < 0:
                self._buf.clear()
                break
            end = self._buf.find(FRAME_END, start + 1)
            if end < 0:
                if start:
                    del self._buf[:start]
                if len(self._buf) > self.max_buffer:
                    self._buf.clear()
                break
            body = unescape(bytes(self._buf[start + 1 : end]))
            del self._buf[: end + 1]
            frame = parse_body(body)
            if frame is None:
                self.bad_frames += 1
            else:
                frames.append(frame)
        return frames


def _valid_mv(value: int) -> int | None:
    return value if CELL_MV_MIN <= value <= CELL_MV_MAX else None


@dataclass(slots=True)
class Summary:
    """Command 0x1000. On the master this is the system aggregate."""

    voltage: float  # V, 0.1 V resolution
    current: float  # A, positive = charging (the BMS itself uses the opposite sign)
    soc: float  # %, master: 0.1 % resolution, slaves: 1 %
    max_cell_mv: int | None
    min_cell_mv: int | None
    max_cell_index: int
    max_cell_pack: int
    min_cell_index: int
    min_cell_pack: int


    @property
    def power(self) -> float:
        """W, positive = charging."""
        return round(self.voltage * self.current, 1)


def decode_summary(plain: bytes, master: bool = False) -> Summary | None:
    """Decode a summary payload (30 bytes on our firmware).

    The master reports SoC as u16 in 0.1 % at [4:6] (e.g. 0x0283 = 64.3 %),
    the slaves as one byte in whole percent at [5] ([4] is 0).
    """
    if len(plain) < 16:
        return None
    raw_v, raw_i, raw_soc = struct.unpack(">HHH", plain[0:6])
    vmax, vmin = struct.unpack(">HH", plain[7:11])
    return Summary(
        voltage=raw_v / 10,
        current=round((32767 - raw_i) / 10, 1),
        soc=raw_soc / 10 if master else float(plain[5]),
        max_cell_mv=_valid_mv(vmax),
        min_cell_mv=_valid_mv(vmin),
        max_cell_index=plain[11],
        max_cell_pack=plain[12],
        min_cell_index=plain[14],
        min_cell_pack=plain[15],
    )


def summary_plausible(summary: Summary) -> bool:
    """Hard limits; frames outside them are garbage and dropped entirely."""
    return (
        PACK_V_MIN <= summary.voltage <= PACK_V_MAX
        and abs(summary.current) <= PACK_I_MAX
        and 0 <= summary.soc <= 100
        and summary.max_cell_mv is not None
        and summary.min_cell_mv is not None
    )


def _median_summary(history: deque[Summary]) -> Summary:
    """Field-wise median of the recent summaries (indices from the newest)."""
    latest = history[-1]
    if len(history) < FILTER_DEPTH:
        return latest
    return replace(
        latest,
        voltage=round(median(s.voltage for s in history), 1),
        current=round(median(s.current for s in history), 1),
        soc=round(median(s.soc for s in history), 1),
        max_cell_mv=int(median(s.max_cell_mv for s in history)),  # type: ignore[misc]
        min_cell_mv=int(median(s.min_cell_mv for s in history)),  # type: ignore[misc]
    )


def _median_cells(history: deque[list[int | None]]) -> list[int | None]:
    """Per-cell median of the recent cell frames (None values ignored)."""
    latest = history[-1]
    if len(history) < FILTER_DEPTH:
        return latest
    out: list[int | None] = []
    for i in range(len(latest)):
        values = [frame[i] for frame in history if frame[i] is not None]
        out.append(int(median(values)) if values else None)
    return out


def decode_cells(plain: bytes) -> list[int | None] | None:
    """Decode N cell voltages (mV); N = payload length / 2 (15 or 16)."""
    count = len(plain) // 2
    if count == 0 or count > MAX_CELLS or len(plain) % 2:
        return None
    return [_valid_mv(struct.unpack(">H", plain[i : i + 2])[0]) for i in range(0, count * 2, 2)]


def decode_text(plain: bytes) -> str:
    """NUL-padded ASCII text (version frames 0x3024 / 0x3025)."""
    return plain.split(b"\x00", 1)[0].decode("ascii", errors="replace")


def decode_temperatures(plain: bytes) -> list[int] | None:
    """EXPERIMENTAL: command 0x1021, assumed degC + 50 (offset unconfirmed)."""
    if not plain:
        return None
    return [b - 50 for b in plain]


def decode_serials(plain: bytes) -> list[str]:
    """Serials listed in a 0x1032 payload (count byte + 19-byte serials)."""
    count = plain[0] if plain else 0
    serials = []
    for i in range(count):
        chunk = plain[1 + i * SERIAL_LEN : 1 + (i + 1) * SERIAL_LEN]
        if len(chunk) == SERIAL_LEN:
            serials.append(chunk.decode("ascii", errors="replace"))
    return serials


_SERIAL_RE = re.compile(r"[0-9A-Z]{19}")


def valid_serial(serial: str) -> bool:
    """True if the header serial looks like a real pack serial."""
    return _SERIAL_RE.fullmatch(serial) is not None


def mask_serial(serial: str) -> str:
    """Serial with the middle hidden (and non-printables as ?), for logs."""
    safe = "".join(c if c.isprintable() else "?" for c in serial)
    return safe[:4] + "*" * max(len(safe) - 8, 0) + safe[-4:]


def serial_match_ratio(frame: Frame) -> float | None:
    """Decoder self-check on a 0x1032 frame of a slave pack.

    The plaintext is a pack count byte followed by the pack serial from the
    header, so a correct keystream gives 1.0.
    """
    if frame.msg_type != TYPE_SERIALS or len(frame.payload) != SERIAL_LEN + 1:
        return None
    plain = frame.plain[1:]
    expected = frame.serial.encode("ascii", errors="replace")
    hits = sum(1 for a, b in zip(plain, expected, strict=True) if a == b)
    return hits / SERIAL_LEN


@dataclass
class PackState:
    """Latest decoded values of one pack."""

    address: int
    serial: str
    soc: float | None = None
    cells_mv: list[int | None] = field(default_factory=list)
    temperatures: list[int] | None = None
    summary: Summary | None = None
    status_raw: bytes | None = None
    versions: dict[int, str] = field(default_factory=dict)
    rejected_frames: int = 0
    _summaries: deque[Summary] = field(
        default_factory=lambda: deque(maxlen=FILTER_DEPTH), repr=False
    )
    _cells: deque[list[int | None]] = field(
        default_factory=lambda: deque(maxlen=FILTER_DEPTH), repr=False
    )

    @property
    def is_master(self) -> bool:
        """True for the master pack (system aggregate in its summary)."""
        return self.address == MASTER_ADDRESS

    @property
    def cell_count(self) -> int:
        """Number of cells seen in the last cell frame (0 if none yet)."""
        return len(self.cells_mv)

    def _valid_cells(self) -> list[int]:
        return [c for c in self.cells_mv if c is not None]

    @property
    def cell_max_mv(self) -> int | None:
        """Highest cell of this pack, from the cell frame."""
        cells = self._valid_cells()
        return max(cells) if cells else None

    @property
    def cell_min_mv(self) -> int | None:
        """Lowest cell of this pack, from the cell frame."""
        cells = self._valid_cells()
        return min(cells) if cells else None

    @property
    def cell_delta_mv(self) -> int | None:
        """Spread between highest and lowest cell of this pack."""
        cells = self._valid_cells()
        return max(cells) - min(cells) if cells else None

    @property
    def cell_max_index(self) -> int | None:
        """1-based index of the highest cell."""
        valid = [(v, i) for i, v in enumerate(self.cells_mv, 1) if v is not None]
        return max(valid)[1] if valid else None


def apply_frame(packs: dict[int, PackState], frame: Frame) -> PackState | None:
    """Update the pack table with one frame. Returns the updated pack."""
    if frame.msg_class not in (CLASS_TELEMETRY, CLASS_INFO):
        return None
    pack = packs.get(frame.address)
    if pack is None or pack.serial != frame.serial:
        pack = PackState(address=frame.address, serial=frame.serial)
        packs[frame.address] = pack
    plain = frame.plain
    if frame.msg_class == CLASS_INFO:
        if frame.command not in (CMD_BMS_VERSION, CMD_PRODUCT_VERSION):
            return None
        pack.versions[frame.command] = decode_text(plain)
        return pack
    if frame.msg_type == TYPE_SUMMARY:
        summary = decode_summary(plain, master=frame.address == MASTER_ADDRESS)
        if summary is None or not summary_plausible(summary):
            pack.rejected_frames += 1
            return None
        pack._summaries.append(summary)
        pack.summary = _median_summary(pack._summaries)
        pack.soc = pack.summary.soc
    elif frame.msg_type == TYPE_CELLS:
        cells = decode_cells(plain)
        if cells is None:
            pack.rejected_frames += 1
            return None
        if pack._cells and len(pack._cells[-1]) != len(cells):
            pack._cells.clear()
        pack._cells.append(cells)
        pack.cells_mv = _median_cells(pack._cells)
    elif frame.msg_type == TYPE_TEMPS:
        pack.temperatures = decode_temperatures(plain)
    elif frame.msg_type == TYPE_STATUS:
        pack.status_raw = plain
    else:
        return None
    return pack
