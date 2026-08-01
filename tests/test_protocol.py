"""Small regression tests for NorthBulb protocol helpers."""

from types import SimpleNamespace

from custom_components.northbulb.config_flow import (
    _is_northbulb,
    _password_is_valid,
)
from custom_components.northbulb.light import _format_ctl, _scale_rgb


def test_rgb_is_scaled_by_brightness() -> None:
    """RGB channels follow the Android app's pre-scaling behavior."""
    assert _scale_rgb((255, 128, 0), 128) == (128, 64, 0)
    assert _format_ctl(128, (255, 128, 0)) == "ctl:128:128:64:0:"


def test_protocol_values_are_clamped_to_bytes() -> None:
    """Corrupt restore data must not produce out-of-range protocol fields."""
    assert _format_ctl(999, (999, -1, 128)) == "ctl:255:255:0:128:"
    assert _format_ctl(-1, (255, 255, 255)) == "ctl:0:0:0:0:"


def test_password_fits_one_ascii_ble_write() -> None:
    """Passwords must fit after the three-byte mk: prefix is added."""
    assert _password_is_valid("0000")
    assert _password_is_valid("a" * 17)
    assert not _password_is_valid("")
    assert not _password_is_valid("a" * 18)
    assert not _password_is_valid("påssword")


def test_discovery_requires_android_app_name_pattern() -> None:
    """The generic FFE0 UART service alone must not claim another device."""
    assert _is_northbulb(SimpleNamespace(name="Kitchen M_light bulb"))
    assert not _is_northbulb(SimpleNamespace(name="Generic FFE0 UART"))
