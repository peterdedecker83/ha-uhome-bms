"""Pure decoder tests (no Home Assistant needed)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "uhome_protocol_test", ROOT / "custom_components" / "uhome_bms" / "protocol.py"
)
protocol = importlib.util.module_from_spec(_spec)
sys.modules["uhome_protocol_test"] = protocol
_spec.loader.exec_module(protocol)

FIXTURE = ROOT / "tests" / "fixtures" / "capture_anonymized.bin"


@pytest.fixture(name="packs")
def packs_fixture() -> dict:
    parser = protocol.FrameParser()
    packs: dict = {}
    for frame in parser.feed(FIXTURE.read_bytes()):
        protocol.apply_frame(packs, frame)
    assert parser.bad_frames == 0
    return packs


def test_escape_roundtrip() -> None:
    data = bytes(range(256))
    assert protocol.unescape(protocol.escape(data)) == data
    assert 0x5E not in protocol.escape(data)
    assert 0x7E not in protocol.escape(data)


def test_escape_mapping() -> None:
    # Verified with the CRC on real frames: 01 means "+1", 02 means "itself".
    assert protocol.unescape(bytes.fromhex("5d01 5d02 7d01 7d02")) == bytes.fromhex("5e5d7e7d")


def test_keystream_generator() -> None:
    assert protocol.keystream(0x291E5717, 12).hex() == "e6f8bbcbbc10ab6dca4953ac"


def test_every_fixture_frame_passes_crc() -> None:
    raw = FIXTURE.read_bytes()
    parts = [p for p in raw.split(b"\x7e") if p.startswith(b"\x5e")]
    assert len(parts) == 238
    for part in parts:
        body = protocol.unescape(part[1:])
        assert protocol.crc16_arc(body[:-2]).to_bytes(2, "big") == body[-2:]


def test_corrupted_frame_is_dropped() -> None:
    raw = bytearray(FIXTURE.read_bytes())
    end = raw.index(0x7E)
    raw[40] ^= 0x01  # flip a payload bit of the first frame
    parser = protocol.FrameParser()
    frames = parser.feed(bytes(raw))
    assert parser.bad_frames == 1
    assert len(frames) == 237
    assert end > 40


def test_parser_handles_split_chunks() -> None:
    raw = FIXTURE.read_bytes()
    whole = protocol.FrameParser().feed(raw)
    parser = protocol.FrameParser()
    split = []
    for i in range(0, len(raw), 7):
        split += parser.feed(raw[i : i + 7])
    assert [f.sequence for f in split] == [f.sequence for f in whole]
    assert len(whole) == 238


def test_four_packs_decoded(packs: dict) -> None:
    assert sorted(packs) == [0x01, 0x02, 0x03, 0xA0]
    for pack in packs.values():
        assert pack.soc == (56.8 if pack.is_master else 56)
        assert pack.cell_count == 15
        assert all(c is not None for c in pack.cells_mv)
        assert all(3200 < c < 3500 for c in pack.cells_mv)
        assert pack.summary.voltage == pytest.approx(50.2, abs=0.15)
        assert abs(pack.summary.current) < 1


def test_imbalanced_pack_detected(packs: dict) -> None:
    unbalanced = packs[0x01]
    assert unbalanced.cell_delta_mv > 100
    assert unbalanced.cell_max_index == 10
    for address in (0x02, 0x03):
        assert packs[address].cell_delta_mv < 15


def test_master_summary_is_system_aggregate(packs: dict) -> None:
    summary = packs[protocol.MASTER_ADDRESS].summary
    assert summary.max_cell_pack == 2
    assert summary.max_cell_index == 10
    assert summary.max_cell_mv == packs[0x01].summary.max_cell_mv


def test_summary_matches_cells(packs: dict) -> None:
    for address in (0x02, 0x03):
        pack = packs[address]
        assert abs(pack.summary.max_cell_mv - pack.cell_max_mv) <= 10
        assert abs(pack.summary.min_cell_mv - pack.cell_min_mv) <= 10


def test_key_self_check() -> None:
    frames = protocol.FrameParser().feed(FIXTURE.read_bytes())
    ratios = [
        protocol.serial_match_ratio(f)
        for f in frames
        if f.msg_type == protocol.TYPE_SERIALS and f.address != protocol.MASTER_ADDRESS
    ]
    assert ratios
    assert min(ratios) == 1.0


def test_sixteen_cells() -> None:
    plain = bytes.fromhex("0d16") * 16
    assert protocol.decode_cells(plain) == [3350] * 16


def test_build_body_roundtrip() -> None:
    frame = protocol.Frame(
        command=0x1005, serial="TESTPACK0000000ABCD", address=0x01, sequence=7,
        seed=0x291E5717, payload=protocol.xor_payload(bytes.fromhex("0d16") * 16, 0x291E5717),
    )
    parsed = protocol.parse_body(protocol.build_body(frame))
    assert parsed == frame
    assert protocol.decode_cells(parsed.plain) == [3350] * 16


def test_out_of_range_cell_is_none() -> None:
    plain = bytes.fromhex("0d16") * 14 + bytes.fromhex("ffff")
    cells = protocol.decode_cells(plain)
    assert cells[-1] is None
    assert cells[0] == 3350


def test_garbage_is_ignored() -> None:
    parser = protocol.FrameParser()
    assert parser.feed(b"\x00\x01\x02\x5e\x10\x00\x7e garbage") == []
    assert parser.bad_frames == 1


def test_master_serial_list() -> None:
    frames = protocol.FrameParser().feed(FIXTURE.read_bytes())
    master = next(
        f for f in frames
        if f.msg_type == protocol.TYPE_SERIALS and f.address == protocol.MASTER_ADDRESS
    )
    serials = protocol.decode_serials(master.plain)
    assert len(serials) == 4
    assert {f.serial for f in frames} == set(serials)


def test_mask_serial() -> None:
    assert protocol.mask_serial("TESTPACK0000000ABCD") == "TEST***********ABCD"


def test_master_soc_has_tenths() -> None:
    plain = bytes.fromhex("01f6" "7fff" "0283" "00" "0d16" "0d10" "0a010101" + "00" * 14)
    assert protocol.decode_summary(plain, master=True).soc == 64.3
    slave = bytes.fromhex("01f6" "7fff" "0040" "00" "0d16" "0d10" "0a010101" + "00" * 14)
    assert protocol.decode_summary(slave).soc == 64


def test_current_positive_when_charging() -> None:
    # The BMS reports charging below 32767 (e.g. -3.5 A while the voltage rises).
    plain = bytes.fromhex("01fb" "7fdc" "0040" "00" "0d16" "0d10" "0a010101" + "00" * 14)
    summary = protocol.decode_summary(plain)
    assert summary.current == 3.5
    assert summary.power == pytest.approx(50.7 * 3.5, abs=0.1)


def test_serial_validation() -> None:
    assert protocol.valid_serial("1416627SLDOPGA12190")
    # Seen live: CRC-valid frame whose serial field held other data.
    assert not protocol.valid_serial('1415B12S\r"\r#\r!\r%184')
    assert protocol.mask_serial('1415B12S\r"\r#\r!\r%184') == "1415***********%184"


def test_version_frames() -> None:
    text = b"AIO_5.8_V157D_23042702" + b"\x00" * 10
    frame = protocol.Frame(
        command=protocol.CMD_PRODUCT_VERSION, serial="TESTPACK0000000MAST",
        address=protocol.MASTER_ADDRESS, sequence=1, seed=0x291E5717,
        payload=protocol.xor_payload(text, 0x291E5717),
    )
    packs: dict = {}
    protocol.apply_frame(packs, frame)
    assert packs[protocol.MASTER_ADDRESS].versions == {
        protocol.CMD_PRODUCT_VERSION: "AIO_5.8_V157D_23042702"
    }


def _summary_plain(volt: float, raw_i: int, soc: int) -> bytes:
    return (
        int(volt * 10).to_bytes(2, "big") + raw_i.to_bytes(2, "big")
        + bytes([0, soc, 0]) + bytes.fromhex("0d160d10" "0a010101") + b"\x00" * 15
    )


def _frame(plain: bytes, command: int = 0x1000) -> object:
    return protocol.Frame(
        command=command, serial="TESTPACK0000000SLV1", address=0x01, sequence=1,
        seed=0x291E5717, payload=protocol.xor_payload(plain, 0x291E5717),
    )


def test_garbage_summary_is_rejected() -> None:
    packs: dict = {}
    protocol.apply_frame(packs, _frame(_summary_plain(50.2, 32767, 60)))
    # Seen live: CRC-valid summary with 357.5 V / +165 A.
    assert protocol.apply_frame(packs, _frame(_summary_plain(357.5, 31117, 61))) is None
    assert packs[0x01].rejected_frames == 1
    assert packs[0x01].summary.voltage == 50.2


def test_single_odd_value_is_smoothed() -> None:
    packs: dict = {}
    for soc in (49, 49, 0, 49, 49):  # seen live: SoC 0 for one frame
        protocol.apply_frame(packs, _frame(_summary_plain(49.7, 32767 + 74, soc)))
        if packs[0x01].summary is not None and len(packs[0x01]._summaries) >= 3:
            assert packs[0x01].soc == 49
    cells = bytes.fromhex("0d16") * 15
    spike = bytes.fromhex("0d16") * 9 + bytes.fromhex("0ea0") + bytes.fromhex("0d16") * 5
    for plain in (cells, cells, spike):
        protocol.apply_frame(packs, _frame(plain, 0x1005))
    assert packs[0x01].cells_mv[9] == 3350
