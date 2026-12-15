"""Decoder for the Uhome / AOBOET BMS monitoring stream (reverse engineered).

This module has NO Home Assistant imports so it can be tested and reused
offline (see ``tools/decode_capture.py`` and ``tests/``).

Wire format (as forwarded by the USR-WIFI232 module, RS232 57600 8N1)::

    0x5E | body (escaped) | 0x7E

Escaping inside the body (PPP-like)::

    5D 01 -> 5D    5D 02 -> 5E    7D 01 -> 7D    7D 02 -> 7E

Unescaped body layout (offsets)::

    0      class        0x10 = telemetry, 0x50 = other (not decoded yet)
    1      type         0x00 summary, 0x01 status flags, 0x02/0x03 unknown,
                        0x05 cell voltages, 0x21 temperatures (?),
                        0x32 serial number list
    2..20  serial       19 ASCII characters, pack serial number
    21..22 02 01        constant
    23..25 ff ff ff     constant
    26     address      0xA0 = master pack, 0x01.. = slave packs
    27..28 sequence     big-endian counter, +1 per frame
    29..32 4 bytes      constant per installation (site/session id?)
    33..34 length       big-endian payload length
    35..   payload      XOR-obfuscated with a fixed keystream (KEYSTREAM)
    -2..-1 checksum     16-bit, algorithm unknown (not verified)

See CLAUDE.md for the full analysis and open questions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import struct

FRAME_START = 0x5E
FRAME_END = 0x7E

CLASS_TELEMETRY = 0x10

TYPE_SUMMARY = 0x00
TYPE_STATUS = 0x01
TYPE_CELLS = 0x05
TYPE_TEMPS = 0x21
TYPE_SERIALS = 0x32

MASTER_ADDRESS = 0xA0
HEADER_LEN = 35
SERIAL_LEN = 19
NUM_CELLS = 15

# Plausibility window for an LFP cell voltage in mV. Values outside are
# reported as None (decoder problem or sensor fault, never trust them).
CELL_MV_MIN = 2000
CELL_MV_MAX = 4000

# XOR keystream, derived from the serial-number frames (type 0x32) of one
# installation. Positions 0-1 were derived from a summary frame where the
# highest cell was cell 1 (the serial frame gives e7 f8 there); position 10
# was corrected empirically (cell 6 came out 768 mV too high in every pack
# with the serial-derived value). Positions beyond 76 are unknown.
KEYSTREAM = bytes.fromhex(
    "e6fabbcbbc10ab6dca4950ac09844e0222c3a3056a3995a24a5d39877ebddc2c10b314"
    "abb7925d691a557af7db8c477e6725d3c96c7f804fbcc1496c62400273783cbb7693e7"
    "8305c09251a154"
)


def unescape(data: bytes) -> bytes:
    """Remove the 5D/7D byte stuffing from a frame body."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        byte = data[i]
        if byte in (0x5D, 0x7D) and i + 1 < n and data[i + 1] in (1, 2):
            out.append(byte if data[i + 1] == 1 else byte + 1)
            i += 2
        else:
            out.append(byte)
            i += 1
    return bytes(out)


def escape(data: bytes) -> bytes:
    """Inverse of :func:`unescape` (used for test fixtures)."""
    out = bytearray()
    for byte in data:
        if byte in (0x5D, 0x7D):
            out += bytes((byte, 1))
        elif byte in (0x5E, 0x7E):
            out += bytes((byte - 1, 2))
        else:
            out.append(byte)
    return bytes(out)


def deobfuscate(payload: bytes) -> bytes:
    """XOR the payload with the keystream (bytes beyond the key are kept)."""
    key = KEYSTREAM
    return bytes(
        b ^ key[i] if i < len(key) else b for i, b in enumerate(payload)
    )


@dataclass(slots=True)
class Frame:
    """One unescaped frame."""

    msg_class: int
    msg_type: int
    serial: str
    address: int
    sequence: int
    payload: bytes  # still obfuscated
    checksum: bytes

    @property
    def plain(self) -> bytes:
        """Deobfuscated payload."""
        return deobfuscate(self.payload)


def parse_body(body: bytes) -> Frame | None:
    """Parse one unescaped frame body (without 0x5E/0x7E)."""
    if len(body) < HEADER_LEN + 2:
        return None
    length = struct.unpack(">H", body[33:35])[0]
    if HEADER_LEN + length + 2 != len(body):
        return None
    serial = body[2 : 2 + SERIAL_LEN].decode("ascii", errors="replace")
    return Frame(
        msg_class=body[0],
        msg_type=body[1],
        serial=serial,
        address=body[26],
        sequence=struct.unpack(">H", body[27:29])[0],
        payload=body[HEADER_LEN : HEADER_LEN + length],
        checksum=body[-2:],
    )


@dataclass
class FrameParser:
    """Stateful splitter: feed raw TCP chunks, get complete frames back."""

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
    """Type 0x00. On the master this is the system aggregate."""

    soc: int
    max_cell_mv: int | None
    min_cell_mv: int | None
    max_cell_index: int
    max_cell_pack: int
    min_cell_index: int
    min_cell_pack: int


def decode_summary(plain: bytes) -> Summary | None:
    """Decode a summary payload (30 bytes)."""
    if len(plain) < 16:
        return None
    vmax, vmin = struct.unpack(">HH", plain[7:11])
    return Summary(
        soc=plain[5],
        max_cell_mv=_valid_mv(vmax),
        min_cell_mv=_valid_mv(vmin),
        max_cell_index=plain[11],
        max_cell_pack=plain[12],
        min_cell_index=plain[14],
        min_cell_pack=plain[15],
    )


def decode_cells(plain: bytes) -> list[int | None] | None:
    """Decode the 15 cell voltages (mV) of a type 0x05 payload."""
    if len(plain) < NUM_CELLS * 2:
        return None
    return [
        _valid_mv(struct.unpack(">H", plain[i : i + 2])[0])
        for i in range(0, NUM_CELLS * 2, 2)
    ]


def decode_temperatures(plain: bytes) -> list[int] | None:
    """EXPERIMENTAL: type 0x21, three bytes, assumed degC + 50 offset."""
    if len(plain) < 3:
        return None
    return [b - 50 for b in plain[:3]]


def serial_match_ratio(frame: Frame) -> float | None:
    """Key self-check on a type 0x32 frame of a slave pack.

    The plaintext of a slave serial frame is one byte followed by the pack
    serial from the header. Positions 0 and 9 of the serial are known to
    differ (see CLAUDE.md), so they are skipped. Returns the fraction of
    matching characters; ~0.94-1.0 means the keystream fits.
    """
    if frame.msg_type != TYPE_SERIALS or len(frame.payload) != SERIAL_LEN + 1:
        return None
    plain = frame.plain[1:]
    expected = frame.serial.encode("ascii", errors="replace")
    checked = [i for i in range(SERIAL_LEN) if i not in (0, 9)]
    hits = sum(1 for i in checked if plain[i] == expected[i])
    return hits / len(checked)


@dataclass
class PackState:
    """Latest decoded values of one pack."""

    address: int
    serial: str
    soc: int | None = None
    cells_mv: list[int | None] = field(default_factory=lambda: [None] * NUM_CELLS)
    temperatures: list[int] | None = None
    summary: Summary | None = None
    status_raw: bytes | None = None

    @property
    def is_master(self) -> bool:
        """True for the master pack (system aggregate in its summary)."""
        return self.address == MASTER_ADDRESS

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
        cells = self.cells_mv
        valid = [(v, i) for i, v in enumerate(cells, 1) if v is not None]
        return max(valid)[1] if valid else None


def apply_frame(packs: dict[int, PackState], frame: Frame) -> PackState | None:
    """Update the pack table with one frame. Returns the updated pack."""
    if frame.msg_class != CLASS_TELEMETRY:
        return None
    pack = packs.get(frame.address)
    if pack is None or pack.serial != frame.serial:
        pack = PackState(address=frame.address, serial=frame.serial)
        packs[frame.address] = pack
    plain = frame.plain
    if frame.msg_type == TYPE_SUMMARY:
        summary = decode_summary(plain)
        if summary is not None:
            pack.summary = summary
            pack.soc = summary.soc
    elif frame.msg_type == TYPE_CELLS:
        cells = decode_cells(plain)
        if cells is not None:
            pack.cells_mv = cells
    elif frame.msg_type == TYPE_TEMPS:
        pack.temperatures = decode_temperatures(plain)
    elif frame.msg_type == TYPE_STATUS:
        pack.status_raw = plain
    else:
        return None
    return pack
