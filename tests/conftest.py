"""Pytest setup for the NorthBulb custom integration."""

import pytest


pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Allow Home Assistant to load this custom integration in flow tests."""
    yield
