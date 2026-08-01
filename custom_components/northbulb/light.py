"""Light platform for NorthBulb."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import logging
from typing import Any, Callable

from bleak.exc import BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    close_stale_connections_by_address,
    establish_connection,
)

from homeassistant.components.bluetooth import (
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_register_callback,
)
from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .const import (
    BLE_CHAR_UUID,
    CONF_CONNECTION_MODE,
    CONF_DEBUG,
    CONF_IDLE_TIMEOUT,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_RESTORE_ON_STARTUP,
    CONNECTION_MODE_IDLE,
    DEFAULT_BRIGHTNESS,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_PASSWORD,
    DEFAULT_RESTORE_ON_STARTUP,
    DEFAULT_RGB,
    DOMAIN,
    STARTUP_WARMUP_TIMEOUT,
)

# Keep a small gap between writes so BlueZ has time to settle, but do not
# stretch it so far that the bulb feels laggy during quick adjustments.
WRITE_DELAY = 0.05

DEVICE_RESOLVE_TIMEOUT = 10.0
DEVICE_RESOLVE_INTERVAL = 0.5
POWER_RESTORE_COOLDOWN = 5.0
_COMMAND_LOCKS: dict[str, asyncio.Lock] = {}
_KNOWN_BLE_DEVICES: dict[str, Any] = {}
_SESSIONS: dict[str, "NorthBulbSession"] = {}
_SESSION_RELEASE_TASKS: dict[str, asyncio.Task[None]] = {}
_SESSION_DISCONNECT_LISTENERS: dict[str, Callable[[], None]] = {}
_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class NorthBulbConfig:
    """Stored config for one bulb."""

    name: str
    mac: str
    password: str
    debug: bool = False
    connection_mode: str = DEFAULT_CONNECTION_MODE
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT
    restore_on_startup: bool = DEFAULT_RESTORE_ON_STARTUP


@dataclass(slots=True)
class NorthBulbExtraStoredData(ExtraStoredData):
    """Color values HA should retain even while the light is off."""

    brightness: int
    rgb: tuple[int, int, int]

    def as_dict(self) -> dict[str, Any]:
        """Return JSON-serializable restore data."""
        return {
            "brightness": self.brightness,
            "rgb": list(self.rgb),
        }


@dataclass(slots=True)
class NorthBulbSession:
    """Reusable BLE session for one bulb."""

    mac: str
    password: str
    debug: bool = False
    connection_mode: str = DEFAULT_CONNECTION_MODE
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT
    ble_device: Any | None = None
    client: BleakClientWithServiceCache | None = None
    authenticated: bool = False
    notifications_enabled: bool = False
    disconnecting: bool = False
    unexpected_disconnect: bool = False


def _scale_rgb(rgb: tuple[int, int, int], brightness: int) -> tuple[int, int, int]:
    factor = _clamp_byte(brightness) / 255.0
    return tuple(_clamp_byte(round(channel * factor)) for channel in rgb)


def _clamp_byte(value: int) -> int:
    """Clamp a restored or requested protocol value to one byte."""
    return max(0, min(255, int(value)))


def _format_ctl(brightness: int, rgb: tuple[int, int, int]) -> str:
    brightness = _clamp_byte(brightness)
    red, green, blue = _scale_rgb(rgb, brightness)
    return f"ctl:{brightness}:{red}:{green}:{blue}:"


def _get_command_lock(mac: str) -> asyncio.Lock:
    """Return a per-bulb lock so commands do not overlap."""
    if mac not in _COMMAND_LOCKS:
        _COMMAND_LOCKS[mac] = asyncio.Lock()
    return _COMMAND_LOCKS[mac]


def _get_session(
    mac: str,
    password: str,
    debug: bool,
    connection_mode: str,
    idle_timeout: int,
) -> NorthBulbSession:
    """Return the cached session for a bulb, updating live settings as needed."""
    session = _SESSIONS.get(mac)
    if session is None:
        session = NorthBulbSession(
            mac=mac,
            password=password,
            debug=debug,
            connection_mode=connection_mode,
            idle_timeout=idle_timeout,
        )
        _SESSIONS[mac] = session
        return session

    if session.password != password:
        session.authenticated = False
    session.password = password
    session.debug = debug
    session.connection_mode = connection_mode
    session.idle_timeout = idle_timeout
    return session


def _cancel_session_release(mac: str) -> None:
    """Cancel any pending idle disconnect for a bulb."""
    task = _SESSION_RELEASE_TASKS.pop(mac, None)
    if task is not None:
        task.cancel()


def _forget_ble_device(mac: str) -> None:
    """Drop any cached BLE device handle for a bulb."""
    _KNOWN_BLE_DEVICES.pop(mac, None)


async def _release_session_later(mac: str, delay: float) -> None:
    """Disconnect a bulb session after a quiet period."""
    try:
        await asyncio.sleep(delay)
        # Use the same lock as commands. This prevents an expiring idle timer
        # from disconnecting a session while a new command is using it.
        async with _get_command_lock(mac):
            if _SESSION_RELEASE_TASKS.get(mac) is not asyncio.current_task():
                return

            session = _SESSIONS.get(mac)
            if session is None:
                return

            _debug_log(
                session.debug,
                "NorthBulb %s: idle timeout reached, releasing session",
                mac,
            )
            # Remove the session before disconnecting. Advertisement callbacks
            # can run during disconnect; without this, an intentional idle
            # release can be mistaken for a power-return event and reconnect.
            # Also unpublish this timer before the disconnect await so unload
            # or a new command cannot cancel it halfway through cleanup.
            _SESSION_RELEASE_TASKS.pop(mac, None)
            _SESSIONS.pop(mac, None)
            await _disconnect_session(session)
    except asyncio.CancelledError:
        return
    finally:
        current = _SESSION_RELEASE_TASKS.get(mac)
        if current is asyncio.current_task():
            _SESSION_RELEASE_TASKS.pop(mac, None)


def _arm_session_release(hass: HomeAssistant, session: NorthBulbSession) -> None:
    """Apply the configured connection-retention policy after a command."""
    _cancel_session_release(session.mac)
    if session.connection_mode != CONNECTION_MODE_IDLE:
        _debug_log(
            session.debug,
            "NorthBulb %s: keeping BLE session open",
            session.mac,
        )
        return

    _debug_log(
        session.debug,
        "NorthBulb %s: scheduling idle disconnect in %ss",
        session.mac,
        session.idle_timeout,
    )
    task = hass.async_create_task(
        _release_session_later(session.mac, session.idle_timeout)
    )
    _SESSION_RELEASE_TASKS[session.mac] = task


def _debug_log(enabled: bool, message: str, *args: Any) -> None:
    """Emit a debug message only when the bulb debug mode is enabled."""
    if enabled:
        _LOGGER.info(message, *args)


async def _resolve_ble_device(hass: HomeAssistant, mac: str, debug: bool) -> Any:
    """Find a BLE device, preferring a cached handle before polling the scanner.

    The NorthBulb Android app keeps a connection around and reconnects by address,
    so we do the same thing here: reuse a previously seen BLE device when possible,
    and only wait on scanner visibility as a fallback.
    """
    cached = _KNOWN_BLE_DEVICES.get(mac)
    if cached is not None:
        _debug_log(debug, "NorthBulb %s: using cached BLE device", mac)
        return cached

    deadline = asyncio.get_running_loop().time() + DEVICE_RESOLVE_TIMEOUT
    while True:
        _debug_log(debug, "NorthBulb %s: resolving Bluetooth device from scanner", mac)
        ble_device = async_ble_device_from_address(hass, mac, connectable=True)
        if ble_device is not None:
            _KNOWN_BLE_DEVICES[mac] = ble_device
            return ble_device

        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            break

        _debug_log(
            debug,
            "NorthBulb %s: device not visible yet, retrying in %.1fs",
            mac,
            DEVICE_RESOLVE_INTERVAL,
        )
        await asyncio.sleep(min(DEVICE_RESOLVE_INTERVAL, remaining))

    raise HomeAssistantError(
        f"Failed to control NorthBulb at {mac}: device was not visible to Home Assistant's Bluetooth scanner"
    )


def _client_is_connected(client: BleakClientWithServiceCache | None) -> bool:
    """Return True when a Bleak client is currently connected."""
    if client is None:
        return False

    connected = getattr(client, "is_connected", False)
    if callable(connected):
        return bool(connected())

    return bool(connected)


def _service_summary(client: BleakClientWithServiceCache | None) -> str:
    """Return a compact summary of the loaded GATT services."""
    if client is None:
        return "client=None"

    try:
        services = getattr(client, "services", None)
    except Exception as err:  # noqa: BLE001 - debug logging must never raise
        return f"services=unavailable({err})"

    if services is None:
        return "services=unavailable"

    service_map = getattr(services, "services", None)
    if isinstance(service_map, dict):
        uuids = list(service_map.keys())
        return f"services={len(uuids)} uuids={uuids}"

    return f"services={type(services).__name__}"


def _log_client_state(session: NorthBulbSession, label: str) -> None:
    """Emit a detailed snapshot of the BLE session state."""
    client = session.client
    _debug_log(
        session.debug,
        "NorthBulb %s: %s client=%s connected=%s authenticated=%s notifications=%s device=%s %s",
        session.mac,
        label,
        type(client).__name__ if client is not None else None,
        _client_is_connected(client),
        session.authenticated,
        session.notifications_enabled,
        getattr(session.ble_device, "name", None),
        _service_summary(client),
    )


async def _disconnect_session(session: NorthBulbSession, *, forget_device: bool = False) -> None:
    """Disconnect and clear a cached BLE session."""
    client = session.client
    _log_client_state(session, "disconnecting")
    session.disconnecting = True
    session.unexpected_disconnect = False
    session.client = None
    session.authenticated = False
    session.notifications_enabled = False
    if forget_device:
        session.ble_device = None
        _forget_ble_device(session.mac)
    try:
        if client is not None:
            with suppress(Exception):
                await client.disconnect()
    finally:
        session.disconnecting = False


async def _ensure_notifications(session: NorthBulbSession) -> None:
    """Enable notifications if the bulb supports them."""
    if session.client is None or session.notifications_enabled:
        return

    _debug_log(session.debug, "NorthBulb %s: enabling notifications", session.mac)

    def _noop_notification_handler(_: int, __: bytearray) -> None:
        """Ignore notification payloads; the APK appears to use them for session setup."""

    try:
        await session.client.start_notify(BLE_CHAR_UUID, _noop_notification_handler)
    except Exception as err:  # noqa: BLE001 - best-effort APK compatibility
        _debug_log(
            session.debug,
            "NorthBulb %s: notification enable skipped: %r",
            session.mac,
            err,
        )
    else:
        session.notifications_enabled = True
        _debug_log(session.debug, "NorthBulb %s: notifications enabled", session.mac)
    finally:
        _log_client_state(session, "after-notify-attempt")


async def _ensure_session(hass: HomeAssistant, session: NorthBulbSession) -> BleakClientWithServiceCache:
    """Make sure the bulb has a connected BLE session."""
    if _client_is_connected(session.client):
        _debug_log(session.debug, "NorthBulb %s: reusing connected BLE session", session.mac)
        return session.client  # type: ignore[return-value]

    if session.client is not None:
        _debug_log(session.debug, "NorthBulb %s: clearing disconnected BLE session", session.mac)
        await _disconnect_session(session)

    ble_device = session.ble_device
    if ble_device is None:
        ble_device = await _resolve_ble_device(hass, session.mac, session.debug)
        session.ble_device = ble_device

    _debug_log(
        session.debug,
        "NorthBulb %s: using BLE device name=%s details=%s",
        session.mac,
        getattr(ble_device, "name", None),
        getattr(ble_device, "details", None),
    )
    _debug_log(session.debug, "NorthBulb %s: closing stale BLE connections", session.mac)
    await close_stale_connections_by_address(session.mac)
    _debug_log(session.debug, "NorthBulb %s: establishing BLE connection", session.mac)

    @callback
    def _async_disconnected(_: BleakClientWithServiceCache) -> None:
        session.authenticated = False
        session.notifications_enabled = False
        if session.disconnecting:
            _debug_log(session.debug, "NorthBulb %s: expected BLE disconnect", session.mac)
            return

        session.unexpected_disconnect = True
        _debug_log(session.debug, "NorthBulb %s: unexpected BLE disconnect", session.mac)
        if listener := _SESSION_DISCONNECT_LISTENERS.get(session.mac):
            listener()

    session.disconnecting = False
    session.unexpected_disconnect = False
    client = await establish_connection(
        BleakClientWithServiceCache,
        ble_device,
        f"{DOMAIN} {session.mac}",
        disconnected_callback=_async_disconnected,
    )
    session.client = client
    session.unexpected_disconnect = False
    session.authenticated = False
    session.notifications_enabled = False
    _debug_log(session.debug, "NorthBulb %s: BLE connection established", session.mac)
    _log_client_state(session, "after-connect")
    return client


async def _authenticate_session(session: NorthBulbSession) -> None:
    """Authenticate a connected session once."""
    if session.client is None or session.authenticated:
        return

    _debug_log(session.debug, "NorthBulb %s: sending auth write", session.mac)
    payload = f"mk:{session.password}".encode("ascii")
    try:
        await session.client.write_gatt_char(BLE_CHAR_UUID, payload, response=True)
        _debug_log(session.debug, "NorthBulb %s: auth write complete (response write)", session.mac)
    except (BleakError, OSError, TimeoutError, ValueError) as err:
        _debug_log(
            session.debug,
            "NorthBulb %s: auth response write failed, retrying without response: %r",
            session.mac,
            err,
        )
        try:
            await session.client.write_gatt_char(BLE_CHAR_UUID, payload, response=False)
        except (BleakError, OSError, TimeoutError, ValueError):
            raise
        _debug_log(session.debug, "NorthBulb %s: auth write complete (no-response write)", session.mac)
    await asyncio.sleep(WRITE_DELAY)
    session.authenticated = True
    _log_client_state(session, "after-auth")


async def _write_command(session: NorthBulbSession, command: str) -> None:
    """Write a single command with verbose diagnostics."""
    if session.client is None:
        raise HomeAssistantError(f"Failed to control NorthBulb at {session.mac}: no active BLE client")

    payload = command.encode("ascii")
    _debug_log(session.debug, "NorthBulb %s: sending command %s", session.mac, command)
    try:
        await session.client.write_gatt_char(BLE_CHAR_UUID, payload, response=True)
        _debug_log(session.debug, "NorthBulb %s: command complete %s (response write)", session.mac, command)
    except (BleakError, OSError, TimeoutError, ValueError) as err:
        _debug_log(
            session.debug,
            "NorthBulb %s: response write failed for %s, retrying without response: %r",
            session.mac,
            command,
            err,
        )
        try:
            await session.client.write_gatt_char(BLE_CHAR_UUID, payload, response=False)
        except (BleakError, OSError, TimeoutError, ValueError):
            raise
        _debug_log(session.debug, "NorthBulb %s: command complete %s (no-response write)", session.mac, command)
    _log_client_state(session, f"after-command-{command}")
    await asyncio.sleep(WRITE_DELAY)


async def _send_commands(
    hass: HomeAssistant,
    mac: str,
    password: str,
    commands: list[str],
    debug: bool,
    connection_mode: str = DEFAULT_CONNECTION_MODE,
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT,
) -> None:
    """Connect to the bulb and send a short command sequence."""
    async with _get_command_lock(mac):
        _cancel_session_release(mac)
        session = _get_session(
            mac,
            password,
            debug,
            connection_mode,
            idle_timeout,
        )
        try:
            for attempt in range(2):
                try:
                    client = await _ensure_session(hass, session)
                    _debug_log(
                        debug,
                        "NorthBulb %s: session ready connected=%s",
                        mac,
                        _client_is_connected(client),
                    )
                    _log_client_state(session, "session-ready")
                    await _authenticate_session(session)
                    await _ensure_notifications(session)
                    for command in commands:
                        await _write_command(session, command)
                    _arm_session_release(hass, session)
                    return
                except (BleakError, OSError, TimeoutError, ValueError) as err:
                    if attempt == 0:
                        _debug_log(
                            debug,
                            "NorthBulb %s: BLE session failed, retrying once: %r",
                            mac,
                            err,
                        )
                        _log_client_state(session, "session-failed")
                        # Keep the cached BLE device handle so we can reconnect
                        # even if the bulb has temporarily stopped advertising.
                        await _disconnect_session(session)
                        _cancel_session_release(mac)
                        continue
                    raise
        except (BleakError, OSError, TimeoutError, ValueError) as err:
            _log_client_state(session, "control-failed")
            _debug_log(debug, "NorthBulb %s: control failed with %r", mac, err)
            await _disconnect_session(session)
            raise HomeAssistantError(
                f"Failed to control NorthBulb at {mac}: {err}"
            ) from err


async def async_warmup_session(
    hass: HomeAssistant,
    mac: str,
    password: str,
    debug: bool,
    restore_commands: list[str] | None = None,
    connection_mode: str = DEFAULT_CONNECTION_MODE,
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT,
) -> None:
    """Pre-connect to a bulb and optionally restore its last HA state."""
    async with _get_command_lock(mac):
        _cancel_session_release(mac)
        session = _get_session(
            mac,
            password,
            debug,
            connection_mode,
            idle_timeout,
        )
        try:
            client = await _ensure_session(hass, session)
            _debug_log(
                debug,
                "NorthBulb %s: startup warmup connected=%s",
                mac,
                _client_is_connected(client),
            )
            _log_client_state(session, "startup-warmup-ready")
            await _authenticate_session(session)
            await _ensure_notifications(session)
            if restore_commands:
                _debug_log(
                    debug,
                    "NorthBulb %s: restoring startup command sequence=%s",
                    mac,
                    restore_commands,
                )
                for command in restore_commands:
                    await _write_command(session, command)
            _arm_session_release(hass, session)
        except (BleakError, OSError, TimeoutError, ValueError) as err:
            _log_client_state(session, "startup-warmup-failed")
            _debug_log(debug, "NorthBulb %s: startup warmup failed with %r", mac, err)
            await _disconnect_session(session)
            raise


async def async_validate_connection(
    hass: HomeAssistant,
    mac: str,
    password: str,
) -> None:
    """Connect, authenticate, and verify the expected writable characteristic.

    The firmware does not acknowledge a correct password, so this validates
    reachability and the GATT shape without claiming that authentication was
    accepted by the bulb.
    """
    async with _get_command_lock(mac):
        _cancel_session_release(mac)
        session = _get_session(
            mac,
            password,
            False,
            DEFAULT_CONNECTION_MODE,
            DEFAULT_IDLE_TIMEOUT,
        )
        try:
            client = await _ensure_session(hass, session)
            services = getattr(client, "services", None)
            get_characteristic = getattr(services, "get_characteristic", None)
            if (
                not callable(get_characteristic)
                or get_characteristic(BLE_CHAR_UUID) is None
            ):
                raise HomeAssistantError(
                    f"NorthBulb at {mac} does not expose characteristic {BLE_CHAR_UUID}"
                )
            await _authenticate_session(session)
        except HomeAssistantError:
            raise
        except (BleakError, OSError, TimeoutError, ValueError) as err:
            raise HomeAssistantError(
                f"Could not validate NorthBulb at {mac}: {err}"
            ) from err
        finally:
            _SESSIONS.pop(mac, None)
            await _disconnect_session(session, forget_device=True)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up NorthBulb lights from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    bulb = NorthBulbConfig(
        name=data["name"],
        mac=data[CONF_MAC],
        password=data.get(CONF_PASSWORD, DEFAULT_PASSWORD),
        debug=data.get(CONF_DEBUG, False),
        connection_mode=data.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE),
        idle_timeout=data.get(CONF_IDLE_TIMEOUT, DEFAULT_IDLE_TIMEOUT),
        restore_on_startup=data.get(
            CONF_RESTORE_ON_STARTUP, DEFAULT_RESTORE_ON_STARTUP
        ),
    )
    _debug_log(
        bulb.debug,
        "NorthBulb %s: setting up entity name=%s debug=%s",
        bulb.mac,
        bulb.name,
        bulb.debug,
    )
    async_add_entities([NorthBulbLight(bulb)])


class NorthBulbLight(RestoreEntity, LightEntity):
    """Representation of one NorthBulb."""

    _attr_has_entity_name = True
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB
    _attr_assumed_state = True

    def __init__(self, bulb: NorthBulbConfig) -> None:
        self._bulb = bulb
        self._is_on = False
        self._available = False
        self._brightness = DEFAULT_BRIGHTNESS
        self._rgb = DEFAULT_RGB
        self._power_restore_task: asyncio.Task[None] | None = None
        self._startup_task: asyncio.Task[None] | None = None
        self._last_power_restore_attempt = 0.0
        self._startup_restore_active = False
        self._session_disconnect_listener = self._async_session_disconnected

    @property
    def name(self) -> str | None:
        """Use the device name for this bulb's primary light entity."""
        return None

    @property
    def unique_id(self) -> str:
        return self._bulb.mac.replace(":", "").lower()

    @property
    def device_info(self) -> DeviceInfo:
        """Group the light under a stable Bluetooth device registry entry."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._bulb.mac)},
            connections={(CONNECTION_BLUETOOTH, self._bulb.mac)},
            name=self._bulb.name,
            manufacturer="NORTH",
            model="NORTHbulb BLE light",
        )

    @property
    def available(self) -> bool:
        """Report whether the last BLE communication succeeded."""
        return self._available

    @property
    def is_on(self) -> bool:
        return self._is_on

    @property
    def brightness(self) -> int:
        return self._brightness

    @property
    def rgb_color(self) -> tuple[int, int, int]:
        return self._rgb

    @property
    def color_mode(self) -> ColorMode:
        """Report the active color mode Home Assistant expects for RGB lights."""
        return ColorMode.RGB

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        """Persist color independently of HA's off-state attributes."""
        return NorthBulbExtraStoredData(self._brightness, self._rgb)

    def _restore_commands(self) -> list[str]:
        """Build commands that make the bulb match HA's desired state."""
        if not self._is_on:
            return ["close"]
        return ["open", _format_ctl(self._brightness, self._rgb)]

    def _cancel_power_restore(self) -> None:
        """Cancel background recovery so a new HA command always wins."""
        task = self._power_restore_task
        self._power_restore_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _async_cancel_startup_warmup(self) -> None:
        """Cancel startup work so a user command or unload always wins."""
        task = self._startup_task
        self._startup_task = None
        self._startup_restore_active = False
        if task is None or task is asyncio.current_task():
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    @callback
    def _set_available(self, available: bool) -> None:
        """Update communication availability without claiming polled state."""
        if self._available == available:
            return
        self._available = available
        self.async_write_ha_state()

    @callback
    def _async_session_disconnected(self) -> None:
        """Queue recovery immediately when Bleak reports a lost connection."""
        self._set_available(False)
        self._async_schedule_power_restore("BLE disconnect")

    @callback
    def _async_bluetooth_device_seen(
        self,
        _: BluetoothServiceInfoBleak,
        __: BluetoothChange,
    ) -> None:
        """Restore state when a powered-on bulb reappears after disconnecting."""
        self._async_schedule_power_restore("returning advertisement")

    @callback
    def _async_schedule_power_restore(self, reason: str) -> None:
        """Reconnect and restore HA state after an unexpected disconnect."""
        session = _SESSIONS.get(self._bulb.mac)
        if (
            session is None
            or self._startup_restore_active
            or (
                not session.unexpected_disconnect
                and _client_is_connected(session.client)
            )
            or (
                self._power_restore_task is not None
                and not self._power_restore_task.done()
            )
        ):
            return

        now = asyncio.get_running_loop().time()
        if now - self._last_power_restore_attempt < POWER_RESTORE_COOLDOWN:
            return
        self._last_power_restore_attempt = now

        commands = self._restore_commands()
        _debug_log(
            self._bulb.debug,
            "NorthBulb %s: %s; restoring desired state with %s",
            self._bulb.mac,
            reason,
            commands,
        )

        async def _async_restore_after_power_return() -> None:
            try:
                await _send_commands(
                    self.hass,
                    self._bulb.mac,
                    self._bulb.password,
                    commands,
                    self._bulb.debug,
                    self._bulb.connection_mode,
                    self._bulb.idle_timeout,
                )
                self._set_available(True)
            except asyncio.CancelledError:
                return
            except HomeAssistantError as err:
                self._set_available(False)
                _debug_log(
                    self._bulb.debug,
                    "NorthBulb %s: power-return state restore failed: %r",
                    self._bulb.mac,
                    err,
                )
            finally:
                if self._power_restore_task is asyncio.current_task():
                    self._power_restore_task = None

        self._power_restore_task = self.hass.async_create_task(
            _async_restore_after_power_return()
        )

    async def async_added_to_hass(self) -> None:
        """Restore the last known state in HA and on the physical bulb."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        last_extra_data = await self.async_get_last_extra_data()
        restore_commands: list[str] | None = None
        if last_state is not None:
            self._is_on = last_state.state == STATE_ON
            restored_data = (
                last_extra_data.as_dict()
                if last_extra_data is not None
                else last_state.attributes
            )
            brightness = restored_data.get("brightness")
            if isinstance(brightness, int):
                self._brightness = _clamp_byte(brightness)

            rgb_color = restored_data.get("rgb", restored_data.get("rgb_color"))
            if isinstance(rgb_color, (list, tuple)) and len(rgb_color) == 3:
                try:
                    self._rgb = tuple(  # type: ignore[assignment]
                        _clamp_byte(int(channel)) for channel in rgb_color
                    )
                except (TypeError, ValueError):
                    self._rgb = DEFAULT_RGB

            restore_commands = self._restore_commands()

        self.async_on_remove(
            async_register_callback(
                self.hass,
                self._async_bluetooth_device_seen,
                {"address": self._bulb.mac},
                BluetoothScanningMode.ACTIVE,
            )
        )
        _SESSION_DISCONNECT_LISTENERS[self._bulb.mac] = (
            self._session_disconnect_listener
        )

        @callback
        def _remove_disconnect_listener() -> None:
            if (
                _SESSION_DISCONNECT_LISTENERS.get(self._bulb.mac)
                is self._session_disconnect_listener
            ):
                _SESSION_DISCONNECT_LISTENERS.pop(self._bulb.mac, None)

        self.async_on_remove(_remove_disconnect_listener)

        # RestoreEntity has loaded HA's desired state at this point. Run the BLE
        # warmup as a tracked background task so an offline bulb cannot block
        # platform setup, while still retaining cancellation and a firm timeout.
        self._startup_restore_active = True

        async def _async_startup_warmup() -> None:
            commands = restore_commands if self._bulb.restore_on_startup else None
            try:
                async with asyncio.timeout(STARTUP_WARMUP_TIMEOUT):
                    await async_warmup_session(
                        self.hass,
                        self._bulb.mac,
                        self._bulb.password,
                        self._bulb.debug,
                        commands,
                        self._bulb.connection_mode,
                        self._bulb.idle_timeout,
                    )
                self._set_available(True)
            except asyncio.CancelledError:
                return
            except TimeoutError:
                self._set_available(False)
                await async_close_session(self._bulb.mac)
                _LOGGER.warning(
                    "NorthBulb %s: startup warmup timed out after %.0fs",
                    self._bulb.mac,
                    STARTUP_WARMUP_TIMEOUT,
                )
            except Exception as err:  # noqa: BLE001 - entity remains available for retry
                self._set_available(False)
                _LOGGER.warning(
                    "NorthBulb %s: startup warmup failed: %r",
                    self._bulb.mac,
                    err,
                )
            finally:
                self._startup_restore_active = False
                if self._startup_task is asyncio.current_task():
                    self._startup_task = None

        self._startup_task = self.hass.async_create_background_task(
            _async_startup_warmup(),
            f"NorthBulb startup warmup {self._bulb.mac}",
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the bulb on, optionally with a new brightness or color."""
        await self._async_cancel_startup_warmup()
        self._cancel_power_restore()
        _debug_log(
            self._bulb.debug,
            "NorthBulb %s: turn_on requested kwargs=%s",
            self._bulb.mac,
            {k: v for k, v in kwargs.items() if k != "password"},
        )
        if "brightness" in kwargs and kwargs["brightness"] is not None:
            self._brightness = _clamp_byte(int(kwargs["brightness"]))

        if "rgb_color" in kwargs and kwargs["rgb_color"] is not None:
            self._rgb = tuple(  # type: ignore[assignment]
                _clamp_byte(int(channel)) for channel in kwargs["rgb_color"]
            )

        # Always reapply the remembered RGB/brightness. The bulb can reset its
        # active color to white during a reconnect even when HA still has the
        # correct optimistic state cached.
        commands = ["open", _format_ctl(self._brightness, self._rgb)]

        _debug_log(
            self._bulb.debug,
            "NorthBulb %s: command sequence=%s brightness=%s rgb=%s",
            self._bulb.mac,
            commands,
            self._brightness,
            self._rgb,
        )
        try:
            await _send_commands(
                self.hass,
                self._bulb.mac,
                self._bulb.password,
                commands,
                self._bulb.debug,
                self._bulb.connection_mode,
                self._bulb.idle_timeout,
            )
        except HomeAssistantError:
            self._set_available(False)
            raise
        self._available = True
        self._is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the bulb off."""
        await self._async_cancel_startup_warmup()
        self._cancel_power_restore()
        _debug_log(
            self._bulb.debug,
            "NorthBulb %s: turn_off requested",
            self._bulb.mac,
        )
        try:
            await _send_commands(
                self.hass,
                self._bulb.mac,
                self._bulb.password,
                ["close"],
                self._bulb.debug,
                self._bulb.connection_mode,
                self._bulb.idle_timeout,
            )
        except HomeAssistantError:
            self._set_available(False)
            raise
        self._available = True
        self._is_on = False
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """Release the cached BLE session when the entity is removed."""
        await super().async_will_remove_from_hass()
        await self._async_cancel_startup_warmup()
        self._cancel_power_restore()
        _cancel_session_release(self._bulb.mac)
        session = _SESSIONS.pop(self._bulb.mac, None)
        if session is None:
            _forget_ble_device(self._bulb.mac)
            return

        _debug_log(self._bulb.debug, "NorthBulb %s: releasing BLE session", self._bulb.mac)
        await _disconnect_session(session, forget_device=True)


async def async_close_session(mac: str) -> None:
    """Close any cached BLE session for a bulb."""
    _cancel_session_release(mac)
    session = _SESSIONS.pop(mac, None)
    if session is None:
        _forget_ble_device(mac)
        return

    _debug_log(session.debug, "NorthBulb %s: closing session from unload", mac)
    await _disconnect_session(session, forget_device=True)


async def async_close_all_sessions() -> None:
    """Close every cached BLE session before Home Assistant shuts down."""
    for mac in list(_SESSIONS):
        await async_close_session(mac)
