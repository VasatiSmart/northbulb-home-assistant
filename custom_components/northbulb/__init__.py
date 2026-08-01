"""NorthBulb integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import CONF_MAC, DOMAIN
from .light import async_close_all_sessions, async_close_session

PLATFORMS: list[str] = ["light"]


def _ensure_shutdown_listener(hass: HomeAssistant) -> None:
    """Register one stop hook that closes any cached BLE sessions."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("shutdown_listener_registered"):
        return

    async def _async_shutdown(_: object) -> None:
        await async_close_all_sessions()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_shutdown)
    data["shutdown_listener_registered"] = True


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the NorthBulb integration from YAML, if present."""
    _ensure_shutdown_listener(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a NorthBulb config entry."""
    _ensure_shutdown_listener(hass)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {**entry.data, **entry.options}

    async def _async_update_listener(
        hass: HomeAssistant, updated_entry: ConfigEntry
    ) -> None:
        hass.data[DOMAIN][updated_entry.entry_id] = {
            **updated_entry.data,
            **updated_entry.options,
        }
        await hass.config_entries.async_reload(updated_entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    # Version 0.2.3 removes the config-entry id from the entity unique id. Keep
    # the existing entity_id and restore history by migrating the registry row
    # before the light platform is forwarded.
    mac_key = entry.data[CONF_MAC].replace(":", "").lower()
    old_unique_id = f"{entry.entry_id}_{mac_key}"
    registry = er.async_get(hass)
    if old_entity_id := registry.async_get_entity_id(
        "light", DOMAIN, old_unique_id
    ):
        if registry.async_get_entity_id("light", DOMAIN, mac_key) is None:
            registry.async_update_entity(
                old_entity_id,
                new_unique_id=mac_key,
            )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a NorthBulb config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    await async_close_session(entry.data[CONF_MAC])
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok
