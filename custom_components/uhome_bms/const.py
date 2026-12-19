"""Constants for the Uhome / AOBOET BMS monitor."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "uhome_bms"
MANUFACTURER: Final = "Uhome / AOBOET (unofficial)"

CONF_PORT: Final = "port"
CONF_SOURCE_IP: Final = "source_ip"
CONF_CAPTURE_DIR: Final = "capture_dir"
CONF_RETENTION_DAYS: Final = "retention_days"
CONF_DEFAULT_CAPTURE_HOURS: Final = "default_capture_hours"

DEFAULT_PORT: Final = 18899
DEFAULT_RETENTION_DAYS: Final = 7
DEFAULT_CAPTURE_HOURS: Final = 72
MAX_CAPTURE_HOURS: Final = 336  # 14 days
SHARE_CAPTURE_DIR: Final = "/share/uhome_bms/captures"
CONFIG_CAPTURE_SUBDIR: Final = "uhome_bms_captures"

# No frame for this long -> entities become unavailable.
STALE_AFTER_SECONDS: Final = 300

# A pack (address + serial) is only accepted after this many valid frames,
# unless the master already listed its serial. Protects against ghost packs.
PACK_ACCEPT_FRAMES: Final = 3
PACK_ACCEPT_WINDOW: Final = 120  # seconds
# The master's serial list (0x1032) is only trusted after this many identical
# lists in a row: the BMS sometimes sends a CRC-valid list with shifted serials.
SERIAL_LIST_CONFIRMATIONS: Final = 3

# Decoder self-check: fraction of matching serial characters considered OK.
KEY_OK_RATIO: Final = 0.95

SERVICE_START_CAPTURE: Final = "start_capture"
SERVICE_STOP_CAPTURE: Final = "stop_capture"
SERVICE_DASHBOARD_CARD: Final = "dashboard_card"
ATTR_LANGUAGE: Final = "language"
ATTR_DURATION_HOURS: Final = "duration_hours"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"


def signal_update(entry_id: str) -> str:
    """Dispatcher signal fired when decoded data changes."""
    return f"{DOMAIN}_{entry_id}_update"


def signal_new_pack(entry_id: str) -> str:
    """Dispatcher signal fired when a pack is seen for the first time."""
    return f"{DOMAIN}_{entry_id}_new_pack"


def signal_new_cells(entry_id: str) -> str:
    """Dispatcher signal fired when the cell count of a pack becomes known."""
    return f"{DOMAIN}_{entry_id}_new_cells"
