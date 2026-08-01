"""Packaging regressions for the NorthBulb custom integration."""

import json
from pathlib import Path


ROOT = Path(__file__).parents[1]
INTEGRATION = ROOT / "custom_components" / "northbulb"


def test_manifest_uses_name_only_discovery() -> None:
    """Generic FFE0 devices must not trigger automatic discovery."""
    manifest = json.loads((INTEGRATION / "manifest.json").read_text())
    assert manifest["bluetooth"] == [
        {"local_name": "M_light*", "connectable": True}
    ]
    assert manifest["dependencies"] == ["bluetooth"]
    assert manifest["iot_class"] == "assumed_state"


def test_english_translation_matches_source_strings() -> None:
    """Custom integration translations must stay synchronized."""
    strings = json.loads((INTEGRATION / "strings.json").read_text())
    english = json.loads((INTEGRATION / "translations" / "en.json").read_text())
    assert english == strings
