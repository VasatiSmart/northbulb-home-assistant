"""Config flow for NorthBulb."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .const import (
    CONF_CONNECTION_MODE,
    CONF_DEBUG,
    CONF_IDLE_TIMEOUT,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_RESTORE_ON_STARTUP,
    CONNECTION_MODE_IDLE,
    CONNECTION_MODE_PERSISTENT,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_PASSWORD,
    DEFAULT_RESTORE_ON_STARTUP,
    DOMAIN,
    MAX_IDLE_TIMEOUT,
    MAX_PASSWORD_BYTES,
    MIN_IDLE_TIMEOUT,
    SETUP_VALIDATION_TIMEOUT,
)
from .light import async_validate_connection

_LOGGER = logging.getLogger(__name__)

MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
DISCOVERY_SCAN_SECONDS = 5.0
PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


def _normalize_mac(value: str) -> str:
    return value.strip().upper()


def _discovery_name(discovery_info: BluetoothServiceInfoBleak) -> str:
    """Return the best advertised name available for a bulb."""
    return (discovery_info.name or "NorthBulb").strip()


def _is_northbulb(discovery_info: BluetoothServiceInfoBleak) -> bool:
    """Match the advertised name used by the original Android app."""
    return "m_light" in _discovery_name(discovery_info).lower()


def _password_is_valid(password: str) -> bool:
    """Return whether a password fits the bulb's single BLE auth write."""
    if not password:
        return False
    try:
        encoded = password.encode("ascii")
    except UnicodeEncodeError:
        return False
    return len(encoded) <= MAX_PASSWORD_BYTES


async def _async_validate_bulb(
    hass: HomeAssistant,
    mac: str,
    password: str,
) -> bool:
    """Return whether a bulb is reachable and exposes the expected GATT shape."""
    try:
        async with asyncio.timeout(SETUP_VALIDATION_TIMEOUT):
            await async_validate_connection(hass, mac, password)
    except Exception as err:  # noqa: BLE001 - setup failures must remain retryable
        _LOGGER.warning("NorthBulb setup validation failed for %s: %r", mac, err)
        return False
    return True


class NorthBulbConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a NorthBulb config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow's temporary discovery results."""
        self._discovered_devices: dict[str, BluetoothServiceInfoBleak] = {}
        self._discovery_info: BluetoothServiceInfoBleak | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> NorthBulbOptionsFlow:
        """Return the options flow Home Assistant initializes for this entry."""
        return NorthBulbOptionsFlow()

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> FlowResult:
        """Handle Bluetooth discovery."""
        mac = _normalize_mac(discovery_info.address)
        _LOGGER.info(
            "NorthBulb Bluetooth discovery matched address=%s name=%s",
            mac,
            discovery_info.name,
        )
        await self.async_set_unique_id(mac)
        self._abort_if_unique_id_configured()

        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {"name": _discovery_name(discovery_info)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm a discovered bulb instead of silently creating an entry."""
        discovery_info = self._discovery_info
        if discovery_info is None:
            return self.async_abort(reason="discovery_info_missing")

        errors: dict[str, str] = {}
        if user_input is not None:
            password = user_input.get(CONF_PASSWORD, DEFAULT_PASSWORD).strip()
            if not _password_is_valid(password):
                errors[CONF_PASSWORD] = "invalid_password"
            else:
                name = _discovery_name(discovery_info)
                mac = _normalize_mac(discovery_info.address)
                if await _async_validate_bulb(self.hass, mac, password):
                    return self.async_create_entry(
                        title=name,
                        data={
                            "name": name,
                            CONF_MAC: mac,
                            CONF_PASSWORD: password,
                        },
                    )
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_PASSWORD, default=DEFAULT_PASSWORD
                    ): PASSWORD_SELECTOR,
                }
            ),
            errors=errors,
            description_placeholders={"name": _discovery_name(discovery_info)},
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Offer automatic discovery first while preserving manual setup."""
        return self.async_show_menu(
            step_id="user",
            # A dict supplies labels directly as well as through translations,
            # which keeps custom integrations readable if HA's translation
            # cache has not refreshed yet.
            menu_options={
                "discovery": "Automatic discovery",
                "manual": "Manual setup",
            },
        )

    async def async_step_discovery(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Force an active scan and add a discovered NorthBulb."""
        if user_input is not None and CONF_MAC in user_input:
            mac = _normalize_mac(user_input[CONF_MAC])
            discovery_info = self._discovered_devices.get(mac)
            if discovery_info is not None:
                await self.async_set_unique_id(mac)
                self._abort_if_unique_id_configured()
                self._discovery_info = discovery_info
                self.context["title_placeholders"] = {
                    "name": _discovery_name(discovery_info)
                }
                return await self.async_step_bluetooth_confirm()

        # Home Assistant normally scans continuously. Requesting an active sweep
        # here makes the Add Integration flow useful when the original passive
        # discovery event was missed, including devices seen through BLE proxies.
        request_active_scan = getattr(bluetooth, "async_request_active_scan", None)
        if request_active_scan is not None:
            await request_active_scan(self.hass, duration=DISCOVERY_SCAN_SECONDS)
        else:
            # Older Home Assistant releases scan actively all the time and do
            # not expose the one-shot scan request API. Give those scanners a
            # complete advertisement window before reading their cache.
            await asyncio.sleep(DISCOVERY_SCAN_SECONDS)

        configured_addresses = {
            _normalize_mac(str(entry.unique_id or entry.data.get(CONF_MAC, "")))
            for entry in self._async_current_entries()
        }
        self._discovered_devices = {
            _normalize_mac(discovery_info.address): discovery_info
            for discovery_info in bluetooth.async_discovered_service_info(
                self.hass, connectable=True
            )
            if _is_northbulb(discovery_info)
            and _normalize_mac(discovery_info.address) not in configured_addresses
        }

        if not self._discovered_devices:
            return self.async_show_form(
                step_id="discovery",
                data_schema=vol.Schema({}),
                errors={"base": "no_devices_found"},
            )

        devices = {
            mac: f"{_discovery_name(discovery_info)} ({mac})"
            for mac, discovery_info in sorted(self._discovered_devices.items())
        }
        return self.async_show_form(
            step_id="discovery",
            data_schema=vol.Schema({vol.Required(CONF_MAC): vol.In(devices)}),
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Add a bulb by Bluetooth address."""
        errors: dict[str, str] = {}

        if user_input is not None:
            name = user_input["name"].strip()
            mac = _normalize_mac(user_input[CONF_MAC])
            password = (
                user_input.get(CONF_PASSWORD, DEFAULT_PASSWORD).strip()
                or DEFAULT_PASSWORD
            )

            if not name:
                errors["name"] = "invalid_name"
            elif not MAC_RE.match(mac):
                errors[CONF_MAC] = "invalid_mac"
            elif not _password_is_valid(password):
                errors[CONF_PASSWORD] = "invalid_password"
            else:
                await self.async_set_unique_id(mac)
                self._abort_if_unique_id_configured()
                if await _async_validate_bulb(self.hass, mac, password):
                    return self.async_create_entry(
                        title=name,
                        data={
                            "name": name,
                            CONF_MAC: mac,
                            CONF_PASSWORD: password,
                        },
                    )
                errors["base"] = "cannot_connect"

        schema = vol.Schema(
            {
                vol.Required("name"): str,
                vol.Required(CONF_MAC): str,
                vol.Optional(
                    CONF_PASSWORD, default=DEFAULT_PASSWORD
                ): PASSWORD_SELECTOR,
            }
        )

        return self.async_show_form(step_id="manual", data_schema=schema, errors=errors)


class NorthBulbOptionsFlow(config_entries.OptionsFlow):
    """Handle options for NorthBulb."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            password = user_input.get(CONF_PASSWORD, DEFAULT_PASSWORD).strip()
            if not _password_is_valid(password):
                errors[CONF_PASSWORD] = "invalid_password"
            else:
                user_input[CONF_PASSWORD] = password
                return self.async_create_entry(data=user_input)

        current_password = self.config_entry.options.get(
            CONF_PASSWORD,
            self.config_entry.data.get(CONF_PASSWORD, DEFAULT_PASSWORD),
        )

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_DEBUG, default=self.config_entry.options.get(CONF_DEBUG, False)
                ): bool,
                vol.Optional(
                    CONF_PASSWORD, default=current_password
                ): PASSWORD_SELECTOR,
                vol.Optional(
                    CONF_CONNECTION_MODE,
                    default=self.config_entry.options.get(
                        CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE
                    ),
                ): vol.In(
                    {
                        CONNECTION_MODE_PERSISTENT: "Persistent connection",
                        CONNECTION_MODE_IDLE: "Disconnect after idle",
                    }
                ),
                vol.Optional(
                    CONF_IDLE_TIMEOUT,
                    default=self.config_entry.options.get(
                        CONF_IDLE_TIMEOUT, DEFAULT_IDLE_TIMEOUT
                    ),
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_IDLE_TIMEOUT, max=MAX_IDLE_TIMEOUT),
                ),
                vol.Optional(
                    CONF_RESTORE_ON_STARTUP,
                    default=self.config_entry.options.get(
                        CONF_RESTORE_ON_STARTUP, DEFAULT_RESTORE_ON_STARTUP
                    ),
                ): bool,
            }
        )

        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
