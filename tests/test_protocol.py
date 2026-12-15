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
        assert pack.soc == 56
        assert all(c is not None for c in pack.cells_mv)
        assert all(3200 < c < 3500 for c in pack.cells_mv)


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
    assert min(ratios) >= 0.8


def test_out_of_range_cell_is_none() -> None:
    plain = bytes.fromhex("0d16") * 14 + bytes.fromhex("ffff")
    cells = protocol.decode_cells(plain)
    assert cells[-1] is None
    assert cells[0] == 3350


def test_garbage_is_ignored() -> None:
    parser = protocol.FrameParser()
    assert parser.feed(b"\x00\x01\x02\x5e\x10\x00\x7e garbage") == []
    assert parser.bad_frames == 1
