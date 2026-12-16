#!/usr/bin/env python3
"""Replace pack serial numbers in a capture before sharing it.

Reads any file supported by decode_capture.py and writes a raw binary
stream (.bin) with fake serials (TESTPACK0000000xxxx), both in the frame
headers and inside the serial-number payloads (0x1032), with a recomputed
CRC. Cell data, sequence numbers and the keystream seed are kept (the seed
is the same on every known installation). Frames that fail the CRC are
dropped.

Usage: python3 tools/anonymize_capture.py INPUT [INPUT ...] -o OUTPUT.bin
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from decode_capture import chunks, protocol


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("inputs", nargs="+", type=Path)
    ap.add_argument("-o", "--output", type=Path, required=True)
    args = ap.parse_args()

    parser = protocol.FrameParser()
    mapping: dict[str, str] = {}
    out = bytearray()

    def fake(serial: str) -> str:
        if serial not in mapping:
            mapping[serial] = f"TESTPACK0000000{len(mapping):04d}"
        return mapping[serial]

    for path in args.inputs:
        for _stamp, data in chunks(path):
            for frame in parser.feed(data):
                new = replace(frame, serial=fake(frame.serial))
                if frame.msg_type == protocol.TYPE_SERIALS:
                    plain = bytearray(frame.plain)
                    n = protocol.SERIAL_LEN
                    for off in range(1, len(plain) - n + 1, n):
                        old = plain[off : off + n].decode("ascii", errors="replace")
                        plain[off : off + n] = fake(old).encode("ascii")
                    new = replace(new, payload=protocol.xor_payload(bytes(plain), frame.seed))
                body = protocol.build_body(new)
                out += bytes([protocol.FRAME_START]) + protocol.escape(body)
                out += bytes([protocol.FRAME_END])
    args.output.write_bytes(bytes(out))
    print(
        f"wrote {args.output}: {len(mapping)} serials replaced, "
        f"{parser.bad_frames} invalid frames dropped"
    )


if __name__ == "__main__":
    main()
