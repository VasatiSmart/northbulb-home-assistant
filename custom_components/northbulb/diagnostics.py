"""Diagnostics support for NorthBulb."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_MAC, CONF_PASSWORD, DOMAIN

TO_REDACT = {CONF_PASSWORD, CONF_MAC, "name", "title", "unique_id"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return safe configuration diagnostics without exposing the password."""
    runtime_data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    return {
        "entry": async_redact_data(
            {
                "title": entry.title,
                "unique_id": entry.unique_id,
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            TO_REDACT,
        ),
        "effective_configuration": async_redact_data(
            dict(runtime_data),
            TO_REDACT,
        ),
    }
