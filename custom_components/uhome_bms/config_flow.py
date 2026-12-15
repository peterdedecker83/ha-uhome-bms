"""Config flow for the Uhome / AOBOET BMS monitor."""

from __future__ import annotations

import ipaddress
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
import voluptuous as vol

from .const import (
    CONF_CAPTURE_DIR,
    CONF_DEFAULT_CAPTURE_HOURS,
    CONF_PORT,
    CONF_RETENTION_DAYS,
    CONF_SOURCE_IP,
    DEFAULT_CAPTURE_HOURS,
    DEFAULT_PORT,
    DEFAULT_RETENTION_DAYS,
    DOMAIN,
    MAX_CAPTURE_HOURS,
)

ACK_RISK = "acknowledge_risk"


def _user_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=65535)
            ),
            vol.Optional(
                CONF_SOURCE_IP,
                description={"suggested_value": defaults.get(CONF_SOURCE_IP, "")},
            ): str,
            vol.Required(ACK_RISK, default=False): bool,
        }
    )


class UhomeBmsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a TCP listener for the BMS stream."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the listening port and the module IP."""
        errors: dict[str, str] = {}
        if user_input is not None:
            source_ip = (user_input.get(CONF_SOURCE_IP) or "").strip()
            if not user_input.get(ACK_RISK):
                errors[ACK_RISK] = "must_acknowledge"
            elif source_ip:
                try:
                    ipaddress.ip_address(source_ip)
                except ValueError:
                    errors[CONF_SOURCE_IP] = "invalid_ip"
            if not errors:
                port = user_input[CONF_PORT]
                await self.async_set_unique_id(f"port_{port}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Uhome BMS (port {port})",
                    data={CONF_PORT: port, CONF_SOURCE_IP: source_ip or None},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=_user_schema(user_input or {}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return UhomeBmsOptionsFlow()


class UhomeBmsOptionsFlow(OptionsFlow):
    """Raw capture settings."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            user_input[CONF_CAPTURE_DIR] = (user_input.get(CONF_CAPTURE_DIR) or "").strip()
            return self.async_create_entry(data=user_input)
        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_CAPTURE_DIR,
                    description={"suggested_value": opts.get(CONF_CAPTURE_DIR, "")},
                ): str,
                vol.Required(
                    CONF_RETENTION_DAYS,
                    default=opts.get(CONF_RETENTION_DAYS, DEFAULT_RETENTION_DAYS),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=60, step=1, mode=selector.NumberSelectorMode.BOX
                    )
                ),
                vol.Required(
                    CONF_DEFAULT_CAPTURE_HOURS,
                    default=opts.get(CONF_DEFAULT_CAPTURE_HOURS, DEFAULT_CAPTURE_HOURS),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=MAX_CAPTURE_HOURS,
                        step=1,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
