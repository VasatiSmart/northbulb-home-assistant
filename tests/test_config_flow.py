"""Home Assistant config and options flow coverage."""

from unittest.mock import AsyncMock

import pytest

from homeassistant import config_entries, data_entry_flow
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.northbulb import config_flow
from custom_components.northbulb.const import (
    CONF_CONNECTION_MODE,
    CONF_DEBUG,
    CONF_IDLE_TIMEOUT,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_RESTORE_ON_STARTUP,
    CONNECTION_MODE_IDLE,
    DOMAIN,
)


async def _open_manual_form(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is data_entry_flow.FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "manual"},
    )


@pytest.mark.asyncio
async def test_manual_setup_validates_before_create(hass, monkeypatch) -> None:
    """Manual setup creates an entry only after live GATT validation."""
    validate = AsyncMock()
    monkeypatch.setattr(config_flow, "async_validate_connection", validate)
    result = await _open_manual_form(hass)
    assert result["type"] is data_entry_flow.FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "Desk bulb", CONF_MAC: "AA:BB:CC:DD:EE:07", CONF_PASSWORD: "0000"},
    )

    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MAC] == "AA:BB:CC:DD:EE:07"
    validate.assert_awaited_once_with(hass, "AA:BB:CC:DD:EE:07", "0000")


@pytest.mark.asyncio
async def test_manual_setup_connection_failure_is_retryable(hass, monkeypatch) -> None:
    """A temporary connection failure returns to the same form for retry."""
    monkeypatch.setattr(
        config_flow,
        "async_validate_connection",
        AsyncMock(side_effect=HomeAssistantError("offline")),
    )
    result = await _open_manual_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "Desk bulb", CONF_MAC: "AA:BB:CC:DD:EE:08", CONF_PASSWORD: "0000"},
    )

    assert result["type"] is data_entry_flow.FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.asyncio
async def test_options_store_startup_and_connection_policy(hass) -> None:
    """Options can change password, idle retention, and startup restore."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Desk bulb",
        unique_id="AA:BB:CC:DD:EE:09",
        data={"name": "Desk bulb", CONF_MAC: "AA:BB:CC:DD:EE:09", CONF_PASSWORD: "0000"},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_DEBUG: True,
            CONF_PASSWORD: "1234",
            CONF_CONNECTION_MODE: CONNECTION_MODE_IDLE,
            CONF_IDLE_TIMEOUT: 90,
            CONF_RESTORE_ON_STARTUP: False,
        },
    )

    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_RESTORE_ON_STARTUP] is False
    assert result["data"][CONF_IDLE_TIMEOUT] == 90
