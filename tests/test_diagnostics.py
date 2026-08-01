"""Diagnostics privacy regressions for NorthBulb."""

from types import SimpleNamespace

import pytest

from custom_components.northbulb.const import DOMAIN
from custom_components.northbulb.diagnostics import async_get_config_entry_diagnostics


@pytest.mark.asyncio
async def test_diagnostics_remove_private_entry_values() -> None:
    """Downloaded diagnostics must not expose bulb or config-entry identity."""
    private_values = {
        "Kitchen bulb",
        "AA:BB:CC:DD:EE:01",
        "not-the-factory-password",
        "entry-unique-id",
    }
    entry = SimpleNamespace(
        entry_id="entry-id",
        title="Kitchen bulb",
        unique_id="entry-unique-id",
        data={
            "name": "Kitchen bulb",
            "mac": "AA:BB:CC:DD:EE:01",
            "password": "not-the-factory-password",
        },
        options={},
    )
    hass = SimpleNamespace(
        data={DOMAIN: {"entry-id": {**entry.data, "debug": True}}}
    )

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    serialized = repr(diagnostics)

    assert not any(value in serialized for value in private_values)
    assert diagnostics["effective_configuration"]["debug"] is True
