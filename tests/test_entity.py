"""Entity identity, availability, and startup task regressions."""

import asyncio
from unittest.mock import Mock

import pytest

from custom_components.northbulb.light import NorthBulbConfig, NorthBulbLight


def test_entity_has_stable_device_identity() -> None:
    """Recreating a config entry must not change the bulb's identity."""
    entity = NorthBulbLight(
        NorthBulbConfig(name="Desk bulb", mac="AA:BB:CC:DD:EE:04", password="0000")
    )

    assert entity.unique_id == "aabbccddee04"
    assert entity.device_info["identifiers"] == {
        ("northbulb", "AA:BB:CC:DD:EE:04")
    }
    assert entity.device_info["name"] == "Desk bulb"
    assert entity._attr_assumed_state is True


def test_availability_tracks_communication(monkeypatch) -> None:
    """Availability changes write state without changing optimistic power state."""
    entity = NorthBulbLight(
        NorthBulbConfig(name="Desk bulb", mac="AA:BB:CC:DD:EE:05", password="0000")
    )
    write_state = Mock()
    monkeypatch.setattr(entity, "async_write_ha_state", write_state)

    entity._set_available(True)

    assert entity.available
    assert not entity.is_on
    write_state.assert_called_once_with()


@pytest.mark.asyncio
async def test_user_action_cancels_startup_warmup() -> None:
    """A real command never waits behind the optional startup task."""
    entity = NorthBulbLight(
        NorthBulbConfig(name="Desk bulb", mac="AA:BB:CC:DD:EE:06", password="0000")
    )
    started = asyncio.Event()

    async def wait_forever() -> None:
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(wait_forever())
    entity._startup_task = task
    entity._startup_restore_active = True
    await started.wait()

    await entity._async_cancel_startup_warmup()

    assert task.cancelled()
    assert entity._startup_task is None
    assert not entity._startup_restore_active
