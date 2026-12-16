"""Diagnostics download for the Uhome / AOBOET BMS monitor."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.core import HomeAssistant

from . import UhomeBmsConfigEntry


def _mask(serial: str) -> str:
    return serial[:4] + "*" * max(len(serial) - 8, 0) + serial[-4:]


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: UhomeBmsConfigEntry
) -> dict[str, Any]:
    """Return decoder state and counters (serials partly masked)."""
    hub = entry.runtime_data
    stats = hub.stats
    return {
        "port": hub.port,
        "source_ip_configured": bool(hub.source_ip),
        "connected_peers": len(hub.active_peers),
        "stats": {
            "connections": stats.connections,
            "rejected_connections": stats.rejected_connections,
            "bytes_received": stats.bytes_received,
            "frames": stats.frames,
            "invalid_frames": stats.invalid_frames,
            "last_frame": stats.last_frame.isoformat() if stats.last_frame else None,
            "decoder_check_ratio": stats.key_ratio,
            "frame_types": stats.frame_types,
        },
        "capture": {
            "active": hub.capture_active,
            "until": hub.capture_until.isoformat() if hub.capture_until else None,
            "dir": str(hub.capture_dir) if hub.capture_dir else None,
        },
        "packs": {
            f"{address:02X}": {
                "serial": _mask(pack.serial),
                "soc": pack.soc,
                "cell_count": pack.cell_count,
                "cells_mv": pack.cells_mv,
                "temperatures_experimental": pack.temperatures,
                "summary": asdict(pack.summary) if pack.summary else None,
                "status_hex": pack.status_raw.hex() if pack.status_raw else None,
            }
            for address, pack in hub.packs.items()
        },
    }
