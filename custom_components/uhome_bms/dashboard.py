"""Build a dashboard card for the actual entities of one config entry.

Entity IDs differ per installation (area or device renames, language) and
the number of packs and cells varies, so the card is generated from the
entity registry instead of being hard-coded. Only built-in cards are used.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import protocol
from .hub import UhomeBmsHub

LABELS: dict[str, dict[str, str]] = {
    "en": {
        "battery": "Battery cells (all packs)",
        "lowest": "Lowest",
        "highest": "Highest",
        "spread": "Spread",
        "highest_in": "Highest in",
        "data": "Data",
        "pack": "Pack",
        "highest_nr": "Highest no.",
        "current": "Current",
        "graph": "Cell spread (48 h)",
        "all": "All packs",
    },
    "nl": {
        "battery": "Batterijcellen (alle packs)",
        "lowest": "Laagste",
        "highest": "Hoogste",
        "spread": "Afwijking",
        "highest_in": "Hoogste in",
        "data": "Data",
        "pack": "Pack",
        "highest_nr": "Hoogste nr.",
        "current": "Stroom",
        "graph": "Afwijking tussen de cellen (48 u)",
        "all": "Alle packs",
    },
}


def _pack_order(address: int) -> tuple[int, int]:
    return (0 if address == protocol.MASTER_ADDRESS else 1, address)


def _pack_label(address: int) -> str:
    return "A0" if address == protocol.MASTER_ADDRESS else f"{address:02X}"


def build_card(hass: HomeAssistant, hub: UhomeBmsHub, language: str | None = None) -> dict[str, Any]:
    """Return a vertical-stack card config for this listener."""
    lang = (language or hass.config.language or "en").split("-")[0]
    text = LABELS.get(lang, LABELS["en"])
    registry = er.async_get(hass)

    def eid(unique_suffix: str, platform: str = "sensor") -> str | None:
        return registry.async_get_entity_id(
            platform, "uhome_bms", f"{hub.entry_id}_{unique_suffix}"
        )

    def entities(pairs: list[tuple[str | None, str]]) -> list[dict[str, str]]:
        return [{"entity": e, "name": n} for e, n in pairs if e is not None]

    cards: list[dict[str, Any]] = []
    system = entities(
        [
            (eid("system_cell_min"), text["lowest"]),
            (eid("system_cell_max"), text["highest"]),
            (eid("system_cell_delta"), text["spread"]),
            (eid("system_cell_max_location"), text["highest_in"]),
            (eid("stream_connected", "binary_sensor"), text["data"]),
        ]
    )
    if system:
        cards.append(
            {"type": "glance", "title": text["battery"], "columns": 5,
             "show_icon": False, "entities": system}
        )

    graph = entities([(eid("system_cell_delta"), text["all"])])
    for address in sorted(hub.packs, key=_pack_order):
        pack = hub.packs[address]
        prefix = f"{pack.serial}_"
        label = f"{text['pack']} {_pack_label(address)}"
        rows = [
            (eid(prefix + "cell_min"), text["lowest"]),
            (eid(prefix + "cell_max"), text["highest"]),
            (eid(prefix + "cell_delta"), text["spread"]),
            (eid(prefix + "cell_max_index"), text["highest_nr"]),
            (eid(prefix + "current"), text["current"]),
        ]
        rows += [(eid(f"{prefix}cell_{i}"), str(i)) for i in range(1, pack.cell_count + 1)]
        pack_entities = entities(rows)
        if pack_entities:
            cards.append(
                {"type": "glance", "title": label, "columns": 5,
                 "show_icon": False, "entities": pack_entities}
            )
        graph += entities([(eid(prefix + "cell_delta"), label)])

    if graph:
        cards.append(
            {"type": "history-graph", "title": text["graph"], "hours_to_show": 48,
             "entities": graph}
        )
    return {"type": "vertical-stack", "cards": cards}
