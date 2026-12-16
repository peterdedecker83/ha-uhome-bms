#!/usr/bin/env python3
"""Offline decoder for captures, without Home Assistant.

Accepts:
  * capture-YYYY-MM-DD.jsonl.gz files written by the integration
  * raw binary stream files (e.g. tests/fixtures/*.bin)
  * logs from the early bms_listen.py script ("hex: .." lines)

Usage:
  python3 tools/decode_capture.py FILE [FILE ...] [--frames] [--summary-only]
"""

from __future__ import annotations

import argparse
import gzip
import importlib.util
import json
from pathlib import Path
import sys

_PROTO = Path(__file__).resolve().parents[1] / "custom_components" / "uhome_bms" / "protocol.py"
_spec = importlib.util.spec_from_file_location("uhome_protocol", _PROTO)
protocol = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules["uhome_protocol"] = protocol
_spec.loader.exec_module(protocol)  # type: ignore[union-attr]


def chunks(path: Path):
    """Yield (timestamp or None, bytes) chunks from any supported file."""
    if path.name.endswith(".jsonl.gz"):
        with gzip.open(path, "rt") as fh:
            for line in fh:
                rec = json.loads(line)
                yield rec["t"], bytes.fromhex(rec["hex"])
        return
    data = path.read_bytes()
    if data[:1] == b"\x5e":
        yield None, data
        return
    stamp = None
    for line in data.decode(errors="replace").splitlines():
        line = line.strip()
        if line[:4].isdigit() and " " in line:
            stamp = line.split(" ", 1)[0]
        elif line.startswith("hex:"):
            yield stamp, bytes(int(x, 16) for x in line[4:].split())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--frames", action="store_true", help="print every frame header")
    ap.add_argument("--summary-only", action="store_true", help="only summary frames")
    args = ap.parse_args()
    parser = protocol.FrameParser()
    packs: dict = {}
    for path in args.files:
        for stamp, data in chunks(path):
            for frame in parser.feed(data):
                pack = protocol.apply_frame(packs, frame)
                tag = f"{stamp or '-'} pack {frame.address:02X}"
                if args.frames:
                    print(f"{tag} cmd={frame.command:04x} seq={frame.sequence} "
                          f"raw={frame.payload.hex()} plain={frame.plain.hex()}")
                    continue
                if pack is None:
                    continue
                if frame.msg_type == protocol.TYPE_SUMMARY and pack.summary:
                    s = pack.summary
                    print(f"{tag} {s.voltage:.1f} V {s.current:+.1f} A SoC {s.soc}% "
                          f"max {s.max_cell_mv} (pack#{s.max_cell_pack} "
                          f"cell {s.max_cell_index}) min {s.min_cell_mv} (pack#{s.min_cell_pack} "
                          f"cell {s.min_cell_index})")
                elif frame.msg_type == protocol.TYPE_CELLS and not args.summary_only:
                    print(f"{tag} cells {pack.cells_mv} spread {pack.cell_delta_mv} mV")
    print(f"# frames failing length/CRC check: {parser.bad_frames}", file=sys.stderr)


if __name__ == "__main__":
    main()
