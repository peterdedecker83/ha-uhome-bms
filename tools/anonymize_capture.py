#!/usr/bin/env python3
"""Replace pack serial numbers and the site id in a capture before sharing it.

Reads any file supported by decode_capture.py and writes a raw binary
stream (.bin) with fake serials (TESTPACK0000000xxxx) and a zeroed 4-byte
site/session field. Cell data is kept, so the file stays useful for
debugging. The frame checksum is NOT recomputed (algorithm unknown); the
decoder does not check it.

Usage: python3 tools/anonymize_capture.py INPUT [INPUT ...] -o OUTPUT.bin
"""

from __future__ import annotations

import argparse
from pathlib import Path

from decode_capture import chunks, protocol


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("inputs", nargs="+", type=Path)
    ap.add_argument("-o", "--output", type=Path, required=True)
    args = ap.parse_args()

    raw = b"".join(data for path in args.inputs for _t, data in chunks(path))
    mapping: dict[bytes, bytes] = {}
    out = bytearray()
    for part in raw.split(bytes([protocol.FRAME_END])):
        if not part.startswith(bytes([protocol.FRAME_START])):
            continue
        body = bytearray(protocol.unescape(part[1:]))
        if len(body) < protocol.HEADER_LEN + 2:
            continue
        serial = bytes(body[2:21])
        if serial not in mapping:
            mapping[serial] = f"TESTPACK0000000{len(mapping):04d}".encode()
        body[2:21] = mapping[serial]
        body[29:33] = b"\x00\x00\x00\x00"
        if body[1] == protocol.TYPE_SERIALS:
            payload = body[35:-2]
            # Slaves list their own serial, the master lists all of them.
            pairs = list(mapping.items()) if len(payload) > 20 else [(serial, mapping[serial])]
            for n, (old, new) in enumerate(pairs):
                base = 1 + n * protocol.SERIAL_LEN
                for i in range(protocol.SERIAL_LEN):
                    if base + i < len(payload):
                        payload[base + i] ^= old[i] ^ new[i]
            body[35:-2] = payload
        out += bytes([protocol.FRAME_START]) + protocol.escape(bytes(body))
        out += bytes([protocol.FRAME_END])
    args.output.write_bytes(bytes(out))
    print(f"wrote {args.output} ({len(mapping)} packs anonymized)")


if __name__ == "__main__":
    main()
