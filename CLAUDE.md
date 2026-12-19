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
- Packs are **child devices** of the "Uhome BMS" system device on HA 2026.9+
  (`dr.ChildDeviceInfo`, `entity._SUPPORTS_CHILD_DEVICES`). Same identifiers
  as the old pack devices, so HA converts them in place (same device id,
  entities and history kept). Child devices have no serial/model fields: the
  serial is a diagnostic `serial_number` sensor. Older HA: regular devices
  with `via_device` (`via_device` is deprecated in 2026.9, removed in 2027.8).
  Device cleanup must include `dr.async_child_entries_for_config_entry`.
- No blocking I/O in the event loop (file writes go through the capture
  thread or the executor).

## Layout

| Path | Purpose |
|---|---|
| `custom_components/uhome_bms/protocol.py` | Framing, unescape, CRC-16/ARC, seeded keystream, decoders, `PackState` |
| `hub.py` | asyncio TCP server (read-only), state, stale timer, capture control, `Store` for capture end time, ghost-pack filter (`_accept_pack`: serial listed by master 0x1032 or 3 valid frames) |
| `capture.py` | Thread that writes daily `capture-YYYY-MM-DD.jsonl.gz` as one complete gzip member per minute (crash-safe), retention cleanup; flushed on `EVENT_HOMEASSISTANT_STOP` |
| `sensor.py` / `binary_sensor.py` / `switch.py` | Entities; pack devices are added on first frame (dispatcher `signal_new_pack`) |
| `config_flow.py` | Port, optional source IP, disclaimer checkbox; options = capture dir/retention/default hours |
| `tools/decode_capture.py` | Offline decoder for `.jsonl.gz`, `.bin` and old `bms_listen.py` logs |
| `tools/anonymize_capture.py` | Replace serials (header + 0x1032 payload), recompute CRC |
| `dashboard.py` | `build_card()` for the `uhome_bms.dashboard_card` action (response-only): card built from the entity registry by unique_id, so entity IDs, pack count and cell count match the installation |
| `examples/dashboard-card.yaml` | Example output of that action (4 packs) |
| `tests/fixtures/capture_anonymized.bin` | 238 frames, 4 packs, ~95 s, anonymized, CRC recomputed |

## Protocol notes (reverse engineered, Dec 2026)

Sources: own captures of the USR-WIFI232 variant (4 packs, 15S) and the
localnodes.net write-up "Decoding the Uhome 5 kWh battery protocol for Home
Assistant" (ESP variant, 16S). Everything below marked *verified* was checked
against our capture.

Physical: BMS master RS232 57600 8N1 → USR-WIFI232 (transparent mode).
Network A: TCP client to `iot.uhomeenergy.com:9999` (cloud). Socket B default
`10.10.100.100:18899` (probably the app's local mode). The BMS pushes frames
every ~2–4 s; the module copies serial data to both sockets.

Frame: `0x5E | escaped body | 0x7E`. Escapes (*verified*: with this mapping
all 238 captured frames pass the CRC, with the reverse mapping only 115):
`5D01→5E`, `5D02→5D`, `7D01→7E`, `7D02→7D`.

| Off | Len | Meaning |
|---|---|---|
| 0 | 2 | command BE: `0x10xx` telemetry, `0x5001` link test |
| 2 | 19 | pack serial (ASCII) |
| 21 | 2 | version: `02 01` here, `02 07` on the ESP variant |
| 23 | 4 | flags; last byte = pack address `A0` master, `01`–`03` slaves |
| 27 | 2 | sequence, +1 per frame, shared counter |
| 29 | 4 | keystream seed BE (`0x291E5717`, same on both known installations) |
| 33 | 2 | payload length BE (*verified*: header + payload + CRC = body length) |
| 35 | n | payload, XOR with `protocol.keystream(seed, n)` (*verified*) |
| -2 | 2 | CRC-16/ARC BE over the unescaped body before the CRC (*verified*) |

Commands (payload after XOR):

| Cmd | Len | Decoded |
|---|---|---|
| `1000` | 30 | summary: `[0:2]` pack voltage ×0.1 V (*verified* 50.2 V vs inverter), `[2:4]` current (32767−raw)×0.1 A, i.e. **BMS raw < 32767 = charging** (*verified* 16-12 against the Sofar: sign matches; per-pack values are the pack's own current — the 4 packs together read ~1.15× the Sofar battery current, correlation 0.97 on 1-min means; the integration reports positive = charging), `[4:6]` SoC: **master u16 ×0.1 %** (0x0283 = 64.3 %), **slaves `[4]`=0 and `[5]` whole %**, `[7:9]` max cell mV, `[9:11]` min cell mV, `[11]` max cell idx, `[12]` max pack position, `[14]` min cell idx, `[15]` min pack position, `[16:18]` probably temperatures. **On the master the max/min fields are the system aggregate** (pack position 1 = A0, 2 = 01, ...). Rest unknown (localnodes: status, daily charge/discharge totals). |
| `1001` | 8 | status/alarm flags? all zero except `[2] = 08` on the imbalanced pack (possible cell over-voltage warning — unconfirmed). Raw hex exposed as diagnostic sensor. |
| `1002` | 1 | unknown (`01` everywhere) |
| `1003` | 1 | unknown (`14` master, `00` slaves) |
| `1005` | 2N | N cell voltages u16 BE mV; N = len/2 (15 here, 16 on the ESP variant) |
| `1021` | 3 | probably temperatures; offset unconfirmed (we use −50; localnodes assumes −40) |
| `1032` | 20 / 77 | `[0]` = number of serials (01 slave, 04 master) + 19-byte serials |
| `3024` | 16 | master only, every ~10–60 min: NUL-padded ASCII BMS version, `AB_16CELLS_2.1` |
| `3025` | 32 | master only: NUL-padded ASCII product version, `AIO_5.8_V157D_23042702` |
| `5001` | 7 | link test (payload `ff…` after XOR). Never answer it: we are read-only. |

History: v0.1.0 used a hard-coded key and the reversed escape mapping. That
produced a fake "+256 mV on cell 6" and a few serial-character mismatches,
which were patched with a key correction. All of that is gone in v0.2.0.

## Open work (good next tasks)

Known BMS quirk: about once per night the BMS sends a **CRC-valid** frame whose
serial field is overwritten (seen: `1415B12S 0d22 0d23 0d21 0d25 184`, i.e.
cell-voltage-like u16 values in bytes 8–15). This created the ghost "pack 03"
in 0.2.0. Since 0.3.0: serials must match `[0-9A-Z]{19}` and, once the master
listed the serials (0x1032), only listed serials are accepted. Since 0.3.1
`hub.async_remove_stale_devices()` removes pack devices with a malformed
serial at setup, and devices whose serial is not in the master list as soon
as that list arrives. Since 0.4.1 the list is only trusted after 3 identical
lists in a row (`SERIAL_LIST_CONFIRMATIONS`; the first list is used
provisionally for accepting frames), and a pack that is sending data is never
removed: on 18-12 one CRC-valid list with pack 02's serial shifted
(`LDOP...2024`) made 0.4.0 delete the live pack 02 device and its entities.

Payload corruption too (16-12, ~7 per day): CRC-valid summaries with e.g.
357.5 V / +165 A, 0.8 V / +438 A, or SoC 0/12 for a single frame, and the
occasional cell frame that looks like another pack's data. Since 0.4.0
`protocol.apply_frame` drops summaries outside hard limits (30–65 V,
|I| ≤ 200 A, SoC 0–100) and publishes the median of the last 3 accepted
summaries / cell frames (`PackState._summaries`, `_cells`).

Slave SoC is a copy of the system SoC (all slaves identical, whole %); the
master gives it in 0.1 % and tracks the Sofar SoC (+0.4 %, Sofar floors).

Full-day check vs the Sofar (16-12): sum of pack currents = 1.19 × Sofar
battery current − 0.7 A, correlation 0.996 (charge ratio 1.14, discharge
1.23). Pack 01 (imbalanced) takes ~11 % of the charge current and almost
nothing (~0 A) during discharge, while 02 carries ~45 %.

Master summary: max/min cell fields are the system aggregate, but **voltage
and current are the master pack's own** (it carries ~25 % of the Sofar
current, like the other packs). System current/power = sum over all packs.
Observed 16-12 (charge pulses): the imbalanced pack 01 takes only ~12 % of
the current (pack 02 ~48 %), its cell 10 peaks at 3.555 V and the pulses stop
there; its spread grows from ~115 mV at rest to ~234 mV while charging.

1. Explain the ~19 % current scale difference vs the Sofar (check during
   discharge too), then decode the remaining `1000` bytes (status, daily
   totals) and `1001` flags.
2. Confirm temperatures (`1021` and `1000[16:18]`): offset 40 or 50.
3. Is the master SoC (0.1 %) the system SoC? It tracks the Sofar SoC.
4. List any other commands from a capture of an hour or longer.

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
