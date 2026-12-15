# CLAUDE.md — ha-uhome-bms

Unofficial, read-only Home Assistant custom integration (domain `uhome_bms`)
that decodes the BMS stream of Uhome / AOBOET LFP batteries, received from
Socket B of the USR-WIFI232 module. Distributed through the HA Marketplace
(HACS built in since HA 2026.11). Owner: @peterdedecker83.

## Hard rules

- **Never write to the BMS socket.** `hub.py` only calls `reader.read()`.
  Do not add `writer.write`, polling or commands, not even "harmless" ones.
- `custom_components/uhome_bms/protocol.py` must stay free of Home Assistant
  imports (used by `tools/` and plain-pytest tests).
- **Never commit real captures or real pack serial numbers.** Fixtures go
  through `tools/anonymize_capture.py`. `.gitignore` blocks `*.jsonl.gz`/`*.log`.
- No manufacturer logos or wording that suggests affiliation. Keep the
  disclaimer in README, config flow and manifest name.
- No blocking I/O in the event loop (file writes go through the capture
  thread or the executor).

## Layout

| Path | Purpose |
|---|---|
| `custom_components/uhome_bms/protocol.py` | Framing, unescape, XOR keystream, decoders, `PackState` |
| `hub.py` | asyncio TCP server (read-only), state, stale timer, capture control, `Store` for capture end time |
| `capture.py` | Thread that writes daily `capture-YYYY-MM-DD.jsonl.gz`, retention cleanup |
| `sensor.py` / `binary_sensor.py` / `switch.py` | Entities; pack devices are added on first frame (dispatcher `signal_new_pack`) |
| `config_flow.py` | Port, optional source IP, disclaimer checkbox; options = capture dir/retention/default hours |
| `tools/decode_capture.py` | Offline decoder for `.jsonl.gz`, `.bin` and old `bms_listen.py` logs |
| `tools/anonymize_capture.py` | Replace serials + site id before sharing |
| `tests/fixtures/capture_anonymized.bin` | 238 frames, 4 packs, ~95 s, anonymized |

## Protocol notes (reverse engineered, Dec 2026)

Physical: BMS master RS232 57600 8N1 → USR-WIFI232 (transparent mode).
Network A: TCP client to `iot.uhomeenergy.com:9999` (cloud). Socket B default
`10.10.100.100:18899` (probably the app's local mode). The BMS pushes frames
every ~2–4 s; the module copies serial data to both sockets.

Frame: `0x5E | escaped body | 0x7E`. Escapes: `5D01→5D`, `5D02→5E`,
`7D01→7D`, `7D02→7E`. Body offsets:

| Off | Len | Meaning |
|---|---|---|
| 0 | 1 | class: `0x10` telemetry, `0x50` seen once per ~30 s (type 01, 7 bytes, undecoded) |
| 1 | 1 | type |
| 2 | 19 | pack serial (ASCII) |
| 21 | 5 | `02 01 ff ff ff` constant |
| 26 | 1 | pack address: `A0` master, `01`, `02`, `03` slaves |
| 27 | 2 | sequence, +1 per frame, shared counter |
| 29 | 4 | constant per installation (site/session id?), zeroed in fixtures |
| 33 | 2 | payload length (BE) |
| 35 | n | payload, XOR with `protocol.KEYSTREAM` |
| -2 | 2 | checksum, algorithm unknown (tried CRC-16 variants over escaped/unescaped/plain data, sums: no match) |

Types (payload after XOR):

| Type | Len | Decoded |
|---|---|---|
| `00` | 30 | summary: `[5]` SoC %, `[7:9]` max cell mV, `[9:11]` min cell mV, `[11]` max cell idx, `[12]` max pack position, `[14]` min cell idx, `[15]` min pack position. **On the master this is the system aggregate** (pack position 1 = A0, 2 = 01, ...). Other bytes unknown. |
| `01` | 8 | status/alarm flags? `00 02 00 00 00 00 00 00` for three packs; the imbalanced pack shows `08` at `[2]` (possible cell over-voltage warning bit — unconfirmed). Undecoded, raw hex in diagnostics. |
| `02` | 1 | unknown (`01` everywhere) |
| `03` | 1 | unknown (`14` master, `00` slaves) |
| `05` | 30 | 15 cell voltages, uint16 BE mV (15S LFP) |
| `21` | 3 | probably temperatures, value − 50 = °C (gives ~19–23 °C). **Unconfirmed.** |
| `32` | 20 / 77 | slave: 1 byte + own serial; master: 1 byte + 4 serials |

### Keystream status

- Positions 1–76 were derived by XOR-ing type `32` payloads with the header
  serials. Positions 0–1 were then replaced by `e6 fa` (the serial frame gives
  `e7 f8`), derived from a summary where the max cell was cell 1. Position 10
  was changed `53 → 50` because cell 6 came out exactly 768 mV high in all packs.
  So the type `32` plaintext differs from the header serial at serial
  index 0 and 9 (and pack 03 at index 13). Unknown why. The self-check
  (`serial_match_ratio`) skips index 0 and 9.
- Open question: is the keystream identical for every installation/firmware?
  If not, derive it at runtime from type `32` frames + summary cross-checks.
- Validation of the decoded values so far: summary max/min/idx matches the
  cell frame of the same pack within a few mV, and the system aggregate
  matched the one imbalanced pack (cell 10 ≈ 3.47 V, spread ≈ 160 mV) that
  explained the observed charge stops.

## Open work (good next tasks)

1. Decode pack voltage / current / remaining capacity / SoH / cycle count
   (probably in the unknown bytes of type `00`, `01`, `02`, `03`, class `0x50`).
   Method: long raw capture during charge and discharge, correlate with the
   Sofar inverter's battery power and voltage in HA history.
2. Confirm temperatures (type `21`) against the vendor app or a thermometer.
3. Find the checksum algorithm (then drop frames that fail it).
4. Runtime keystream derivation for other installations.
5. Optional: map pack position numbers to addresses explicitly.

## Dev commands

```bash
ruff check custom_components tools tests
pytest -q                                  # plain pytest: protocol tests only
pip install -r requirements_test.txt && pytest -q   # + HA integration tests
python3 tools/decode_capture.py tests/fixtures/capture_anonymized.bin --summary-only
```

Tested with pytest-homeassistant-custom-component on HA 2026.2.3 (Python
3.13) and 2026.10.4 (Python 3.14). Bump `manifest.json` `version` for each
release and create a GitHub release with tag `vX.Y.Z`.
