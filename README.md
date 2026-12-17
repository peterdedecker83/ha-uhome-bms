# Uhome / AOBOET BMS monitor for Home Assistant (unofficial)

[![GitHub release](https://img.shields.io/github/v/release/peterdedecker83/ha-uhome-bms)](https://github.com/peterdedecker83/ha-uhome-bms/releases)
[![Validate](https://github.com/peterdedecker83/ha-uhome-bms/actions/workflows/validate.yml/badge.svg)](https://github.com/peterdedecker83/ha-uhome-bms/actions/workflows/validate.yml)
[![Tests](https://github.com/peterdedecker83/ha-uhome-bms/actions/workflows/tests.yml/badge.svg)](https://github.com/peterdedecker83/ha-uhome-bms/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/github/license/peterdedecker83/ha-uhome-bms)](LICENSE)

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=peterdedecker83&repository=ha-uhome-bms&category=integration)
[![Open your Home Assistant instance and start setting up the Uhome / AOBOET BMS monitor.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=uhome_bms)

Local, read-only monitoring of Uhome / AOBOET LFP home batteries in Home
Assistant: state of charge and **every cell voltage of every pack**, decoded
from the data stream that the battery's USR-WIFI232 WiFi module already sends.
No cloud account needed, no changes to the battery and nothing is ever sent
to the BMS.

> [!CAUTION]
> **Unofficial project. Read this before installing.**
>
> - This project is **not affiliated with, endorsed by or supported by** Uhome
>   Smart Energy (Wuxi) Co., Ltd., AOBO Environmental New Energy (Wuxi) Co., Ltd.
>   (AOBOET), any distributor or any installer. All product names are used only
>   to describe compatibility; they are the property of their owners.
> - The data format was **reverse engineered** from a single installation.
>   Decoded values may be wrong. Do not base safety decisions on them.
> - Changing the settings of the WiFi module, or using this integration, may
>   **affect the support or warranty** you get from the manufacturer or your
>   installer. Talk to them first if that matters to you.
> - The software is provided **"as is", without any warranty** (see
>   [LICENSE](LICENSE)). You use it entirely at your own risk.

## What you get

For the whole system (from the master pack's summary):

- state of charge (0.1 % resolution), total current and power (sum of all
  packs, positive = charging), highest and lowest cell voltage, cell spread
- the location of the highest and lowest cell (`pack #2, cell 10`)
- BMS version and product version (as reported by the master, e.g. `AIO_5.8_...`)
- stream connectivity, last frame time, frame counter, invalid-frame counter
  (frames failing the checksum are dropped), decoder self-check
- a **Raw capture** switch to log the raw stream to files for a few days

For every pack (created automatically when a pack is seen; on Home Assistant
2026.9 and newer each pack is a sub-device of the *Uhome BMS* device, on older
versions a separate device linked to it):

- pack voltage, current and power (positive = charging); the SoC on a slave
  pack is a copy of the system SoC, not the pack's own
- every cell voltage (mV); the number of cells (15 or 16) is taken from the data
- highest cell, lowest cell, cell spread, number of the highest cell
- serial number and raw status flags (diagnostic; status in hex, meaning not
  decoded yet)
- 3 temperatures (**experimental**, disabled by default; meaning not confirmed)

A large cell spread in one pack while the others are balanced (for example
150 mV against 5 mV) is a typical reason why a battery stops charging long
before it is full: one cell reaches its over-voltage limit first.

## Dashboard card

The integration builds a card for **your** installation: with your entity
IDs (also when Home Assistant put the area in them), your number of packs
and cells, using only built-in cards. It shows the lowest cell, highest cell
and spread for the whole battery and for every pack, all cell voltages per
pack, the current per pack and a 48-hour graph of the cell spread. It leaves
out what the inverter and the energy dashboard already show (SoC, total
power).

1. **Developer tools → Actions**, choose **Uhome / AOBOET BMS monitor:
   Generate dashboard card** (`uhome_bms.dashboard_card`), optionally pick
   the language (`en` or `nl`), and select **Perform action**.
2. Copy the text under `yaml:` from the response.
3. **Dashboard → Edit → Add card → Manual**, paste it and save.

Run the action again after adding or replacing a pack.
[`examples/dashboard-card.yaml`](examples/dashboard-card.yaml) shows what the
result looks like for four packs.

## How it works

```
BMS (RS232, 57600 8N1) ──> USR-WIFI232 module ──Socket A──> manufacturer cloud (unchanged)
                                               └─Socket B──> Home Assistant :18899 (this integration)
```

The USR-WIFI232 module copies everything it receives from the BMS to both of
its sockets. Socket A goes to the manufacturer cloud and is left untouched.
Socket B is a TCP **client**; you point it at Home Assistant and this
integration listens for it. The integration only reads. There is no code path
that writes to the socket, so nothing can reach the BMS.

## Requirements

- A Uhome / AOBOET battery whose WiFi module is a **USR-WIFI232** (web
  interface titled *Wifi-Uart Setting*, Network A pointing to
  `iot.uhomeenergy.com`). Newer models with an ESP-based module are not
  supported (yet).
- Home Assistant 2026.2 or newer. On 2026.11 and newer it installs through the
  built-in **Marketplace**.
- Network access **from the WiFi module to Home Assistant** on the chosen TCP
  port (default 18899). If the battery is on a separate VLAN, add a firewall
  rule for that direction only.

## Installation

### Marketplace (Home Assistant 2026.11+)

Quickest way: use the buttons below. The first opens this repository in the
Marketplace of your own Home Assistant (old HACS links redirect to the
Marketplace); after installing, the second starts the setup.

[![Open this repository in the Marketplace of your Home Assistant.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=peterdedecker83&repository=ha-uhome-bms&category=integration)
[![Start setting up the Uhome / AOBOET BMS monitor in your Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=uhome_bms)

Or by hand:

1. **Settings → Marketplace → Add from link**.
2. Enter `peterdedecker83/ha-uhome-bms`, type *Integration*, select **Add**.
3. Open the repository in the Marketplace and install it. A restart is only
   needed for updates.

### Manual

Copy `custom_components/uhome_bms` into the `custom_components` folder of your
configuration directory and restart Home Assistant.

## Configuration

### 1. Add the integration

**Settings → Devices & services → Add integration → Uhome / AOBOET BMS monitor**,
or use the *Add integration* button at the top of this page.

| Field | Meaning |
|---|---|
| TCP port | Port to listen on. Default `18899` (the module's default Socket B port). |
| IP address of the WiFi module | Optional but recommended: only accept connections from this IP. |
| Disclaimer | Must be acknowledged. |

Home Assistant OS runs the core container on the host network, so the port is
opened directly on the Home Assistant IP. No port forwarding is needed.

### 2. Point Socket B of the WiFi module to Home Assistant

Open the module's web interface (`http://<module-ip>/`, page *Wifi-Uart
Setting*) and **write down the current settings first**. Then change only
Socket B:

| Setting | Value |
|---|---|
| Open the SocketB function | `on` |
| Protocol | `TCP` |
| Port | `18899` (or the port you configured) |
| Server Address | the IP address of Home Assistant |
| TCPB Time out | `0` |

Leave **Network A** (the cloud connection) and the UART settings unchanged.
Applying the settings restarts the module, so the cloud connection drops for a
few seconds.

> [!NOTE]
> The default Socket B target `10.10.100.100:18899` is probably what the
> official app uses for its *local* mode (the phone joins the module's own WiFi
> and receives the same stream). While Socket B points to Home Assistant, that
> local app mode will most likely not work. Restore the original value to
> undo.

Within a few seconds **Stream connected** turns on and the pack devices appear.

## Raw capture (debug logging)

To help improve the decoder, the integration can log the raw byte stream,
exactly as received, for a limited time.

- **Switch:** *Raw capture* on the *Uhome BMS* device. It runs for the default
  duration from the options (72 h) and then stops by itself, also across
  restarts.
- **Actions:** `uhome_bms.start_capture` (optional `duration_hours`, max 336)
  and `uhome_bms.stop_capture`.
- **Files:** one gzip file per day, `capture-YYYY-MM-DD.jsonl.gz`, in
  `/share/uhome_bms/captures` on Home Assistant OS (kept out of the regular
  configuration backups), otherwise `uhome_bms_captures` in the configuration
  folder. The folder can be changed in the options. Files older than the
  retention period (default 7 days) are deleted automatically.
- **Format:** one JSON object per line: `{"t": "<UTC time>", "peer": "<ip>", "hex": "<raw bytes>"}`.
  Data is written once per minute as a complete gzip block, so a file stays
  readable with `zcat` even after a crash or restart.
- **Size:** a few MB per day compressed, depending on the number of packs.

Decode captures offline, without Home Assistant:

```bash
python3 tools/decode_capture.py capture-2026-12-16.jsonl.gz --summary-only
python3 tools/decode_capture.py capture-2026-12-16.jsonl.gz --frames   # every frame
```

> [!IMPORTANT]
> Captures contain your **pack serial numbers**. Before sharing one in an
> issue, run `python3 tools/anonymize_capture.py capture-*.jsonl.gz -o shared.bin`
> and share the `.bin` file.

## Known limitations

- Every frame is checked with its CRC; invalid frames are dropped and
  counted. The *Decoder self-check* sensor should read 100 %. If it is lower,
  the payload obfuscation of your firmware probably differs; please open an
  issue with an anonymized capture.
- Pack voltage and current were checked against the inverter (Sofar
  ME3000SP) over a full day of charging and discharging: the summed pack
  current follows the inverter's battery current (correlation 0.996) but
  reads about 19 % higher; the cause (BMS or inverter measurement) is
  unknown. The temperatures are not confirmed yet.
- The BMS now and then sends a frame with a valid checksum but garbage
  content (wrong serial, or e.g. 357 V / 165 A, or SoC 0 for one frame).
  Frames outside hard limits are dropped, and all values are the median of
  the last three frames, so single odd frames never reach the sensors. This
  adds a few seconds of delay.
- Alarms, SoH, cycle count and daily energy totals are not decoded yet.
- Only one WiFi module per listener. Use a second port for a second battery
  system.

## Troubleshooting

| Symptom | Check |
|---|---|
| *Stream connected* stays off | Firewall from the module's VLAN to Home Assistant, Socket B server address and port, module IP filter in the integration. |
| Connection is rejected (warning in the log) | The source IP filter does not match the module's IP. |
| Values look wrong | *Decoder self-check* sensor, then open an issue with an anonymized capture. |
| A pack device appears twice, one copy with only 11 entities | A ghost pack: the BMS occasionally sends a frame whose serial field is overwritten with other data (seen on 16-12-2026). Fixed in 0.3.0: such frames are dropped and only serials listed by the master are accepted. Since 0.3.1 leftover ghost devices are removed automatically once the master sends its pack list (within about a minute after start). Otherwise open the stale device and choose **Delete**. |
| An older capture file gives "invalid block type" with `zcat` | Files written before 0.3.0 could contain an unfinished block after a restart. `tools/decode_capture.py` reads them anyway. Since 0.3.0 files are written in complete blocks every minute. |
| Setup fails: cannot listen on port | Another integration or add-on already uses the port; pick another port on both sides. |

## Development

```bash
pip install ruff -r requirements_test.txt
ruff check custom_components tools tests
pytest -q
```

`custom_components/uhome_bms/protocol.py` has no Home Assistant imports and
can be used on its own. See [CLAUDE.md](CLAUDE.md) for the protocol notes and
open questions.

## Credits

The CRC algorithm, the keystream generator and several field descriptions
come from the write-up *Decoding the Uhome 5 kWh battery protocol for Home
Assistant* on [localnodes.net](https://www.localnodes.net/blog/uhome-battery-protocol.html)
(ESP-based variant). They were verified against captures of the
USR-WIFI232 variant.

## License

[MIT](LICENSE). No warranty of any kind.
