"""Entity registry migration coverage for upgrades to stable identity."""

from unittest.mock import AsyncMock

import pytest

from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.northbulb import async_setup_entry
from custom_components.northbulb.const import CONF_MAC, CONF_PASSWORD, DOMAIN


@pytest.mark.asyncio
async def test_old_unique_id_is_migrated_before_platform_setup(hass, monkeypatch) -> None:
    """An upgrade keeps the existing entity_id and its restore history."""
    mac = "AA:BB:CC:DD:EE:10"
    mac_key = "aabbccddee10"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Desk bulb",
        unique_id=mac,
        data={"name": "Desk bulb", CONF_MAC: mac, CONF_PASSWORD: "0000"},
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "light",
        DOMAIN,
        f"{entry.entry_id}_{mac_key}",
        config_entry=entry,
        suggested_object_id="desk_bulb",
    )
    forward = AsyncMock()
    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", forward)

    await async_setup_entry(hass, entry)

    migrated = registry.async_get(old.entity_id)
    assert migrated is not None
    assert migrated.unique_id == mac_key
    forward.assert_awaited_once()
