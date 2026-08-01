"""Regression coverage for intentional idle session release."""

import asyncio

import pytest

from custom_components.northbulb import light


@pytest.mark.asyncio
async def test_idle_release_removes_session_before_disconnect(monkeypatch) -> None:
    """An intentional release cannot look like a power-return disconnect."""
    mac = "AA:BB:CC:DD:EE:FF"
    session = light.NorthBulbSession(mac=mac, password="0000")
    light._SESSIONS[mac] = session
    disconnected = False

    async def fake_disconnect(target: light.NorthBulbSession) -> None:
        nonlocal disconnected
        assert target is session
        assert mac not in light._SESSIONS
        disconnected = True

    monkeypatch.setattr(light, "_disconnect_session", fake_disconnect)
    task = asyncio.create_task(light._release_session_later(mac, 0))
    light._SESSION_RELEASE_TASKS[mac] = task
    await task

    assert disconnected
    assert mac not in light._SESSION_RELEASE_TASKS


@pytest.mark.asyncio
async def test_close_forgets_device_without_live_session() -> None:
    """Unloading an idle-disconnected entry must clear its cached BLE handle."""
    mac = "AA:BB:CC:DD:EE:01"
    light._KNOWN_BLE_DEVICES[mac] = object()

    await light.async_close_session(mac)

    assert mac not in light._KNOWN_BLE_DEVICES
