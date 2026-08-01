"""Connection validation coverage for setup flows."""

from types import SimpleNamespace

import pytest

from homeassistant.exceptions import HomeAssistantError

from custom_components.northbulb import light
from custom_components.northbulb.const import BLE_CHAR_UUID


class _Services:
    def __init__(self, characteristic: object | None) -> None:
        self._characteristic = characteristic

    def get_characteristic(self, uuid: str) -> object | None:
        assert uuid == BLE_CHAR_UUID
        return self._characteristic


@pytest.mark.asyncio
async def test_validation_authenticates_and_cleans_up(monkeypatch) -> None:
    """A valid GATT shape is authenticated and never left connected by setup."""
    mac = "AA:BB:CC:DD:EE:02"
    client = SimpleNamespace(services=_Services(object()))
    authenticated = False
    disconnected = False

    async def fake_ensure(hass, session):
        session.client = client
        return client

    async def fake_authenticate(session):
        nonlocal authenticated
        authenticated = True

    async def fake_disconnect(session, *, forget_device=False):
        nonlocal disconnected
        assert forget_device
        disconnected = True

    monkeypatch.setattr(light, "_ensure_session", fake_ensure)
    monkeypatch.setattr(light, "_authenticate_session", fake_authenticate)
    monkeypatch.setattr(light, "_disconnect_session", fake_disconnect)

    await light.async_validate_connection(object(), mac, "0000")

    assert authenticated
    assert disconnected
    assert mac not in light._SESSIONS
    light._COMMAND_LOCKS.pop(mac, None)


@pytest.mark.asyncio
async def test_validation_rejects_missing_characteristic(monkeypatch) -> None:
    """A similarly named device without FFE1 cannot be configured."""
    mac = "AA:BB:CC:DD:EE:03"
    client = SimpleNamespace(services=_Services(None))

    async def fake_ensure(hass, session):
        session.client = client
        return client

    async def fake_disconnect(session, *, forget_device=False):
        return None

    monkeypatch.setattr(light, "_ensure_session", fake_ensure)
    monkeypatch.setattr(light, "_disconnect_session", fake_disconnect)

    with pytest.raises(HomeAssistantError, match="does not expose characteristic"):
        await light.async_validate_connection(object(), mac, "0000")

    assert mac not in light._SESSIONS
    light._COMMAND_LOCKS.pop(mac, None)
