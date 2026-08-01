# NorthBulb / North Connected Home for Home Assistant

[![Tests](https://github.com/VasatiSmart/northbulb-home-assistant/actions/workflows/tests.yml/badge.svg)](https://github.com/VasatiSmart/northbulb-home-assistant/actions/workflows/tests.yml)
[![HACS and Hassfest validation](https://github.com/VasatiSmart/northbulb-home-assistant/actions/workflows/validate.yml/badge.svg)](https://github.com/VasatiSmart/northbulb-home-assistant/actions/workflows/validate.yml)
[![License: GPL v3 or later](https://img.shields.io/badge/License-GPLv3%2B-blue.svg)](LICENSE)

Custom Home Assistant integration for NORTHbulb Bluetooth bulbs sold for use
with the **North Connected Home** Android app. It communicates locally over
Bluetooth Low Energy (BLE) and does not require the mobile app or a cloud
account.

This is an unofficial community compatibility project. It is not affiliated
with, sponsored by, or endorsed by NORTH, North Connected Home, or the original
app developer or device manufacturer.

[![Open NorthBulb in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=VasatiSmart&repository=northbulb-home-assistant&category=integration)

## What it does

- Adds one `light` entity per bulb
- Talks to the bulb directly over BLE
- Supports on/off, brightness, and RGB color
- Handles the app's default authentication step with `mk:0000`

## Install with HACS

Use the button above, or add this repository to HACS manually:

1. Open HACS in Home Assistant.
2. Open the three-dot menu and choose **Custom repositories**.
3. Add `https://github.com/VasatiSmart/northbulb-home-assistant`.
4. Select **Integration** as the category.
5. Install **NorthBulb (North Connected Home)** and restart Home Assistant.

## Manual install

Copy `custom_components/northbulb/` into your Home Assistant `custom_components/`
directory, then restart Home Assistant.

## Add bulbs

In Home Assistant:

1. Go to Settings
2. Open Devices & services
3. Home Assistant should auto-detect nearby `M_light` devices over Bluetooth
4. If it does not, choose Add integration and search for `NorthBulb`
5. Choose `Automatic discovery` to force a fresh active Bluetooth scan
6. Select the bulb that appears, or use `Manual setup` if needed

Submitting the discovery page again after a no-device result runs another scan.
Already configured bulbs are left out of the selection list. Bluetooth
discovery always asks for confirmation and the bulb password before creating
an entry; it never silently claims a generic FFE0 device.
Before saving, setup connects to the selected address and verifies that its GATT
services contain the FFE1 control characteristic. A temporary failure returns
to the form so you can power the bulb on, close the mobile app, and retry. The
firmware does not acknowledge whether the password itself was accepted.
The forced scan follows the Android app's matching behavior and accepts an
advertised name containing `M_light`, even if it does not begin with that text.

Each bulb needs:

- A friendly name
- The bulb's Bluetooth MAC address
- The bulb password, if it is not `0000`

To troubleshoot connection problems:

1. Open the NorthBulb integration entry
2. Choose `Options`
3. Turn on `Enable debug logging`

Debug logs include Bluetooth MAC addresses so multiple bulbs can be
distinguished during connection troubleshooting. Redact those addresses before
posting logs publicly. Downloaded integration diagnostics redact the password,
bulb name, MAC address, config-entry title, and unique ID automatically.

The same Options page also has a per-bulb connection policy:

- `Persistent connection` keeps the GATT session open for the fastest response.
  This remains the default and uses one Bluetooth connection slot per bulb.
- `Disconnect after idle` releases the session after the configured 30-600
  second idle timeout. The first command after a disconnect takes longer while
  Home Assistant reconnects, but this frees scarce local or BLE-proxy slots.

The Options page can also update the bulb password. Passwords must contain
1-17 ASCII characters so `mk:<password>` fits in one normal BLE write.
`Restore physical state at startup` is enabled by default. Disable it if Home
Assistant should reconnect and warm the session without sending its saved
on/off, brightness, or RGB state back to the bulb.

That adds extra logs around Bluetooth discovery, device lookup, connection, auth, command writes, GATT service cache state, and disconnect/reconnect cleanup.
The integration also reuses the last known BLE device handle and keeps a reusable BLE session per bulb, so it is much less sensitive to advertising timing than a one-shot scan.
By default it keeps that BLE session open so quick toggles can reuse the same
connection. The optional idle-disconnect policy safely releases it when slot
capacity matters more than first-command latency.
It authenticates first, then enables notifications on the `ffe1` characteristic, which mirrors the Android app's connect flow more closely.
If a connection attempt fails, the integration keeps the cached BLE device handle for the next retry so it can reconnect directly even when the bulb is temporarily not advertising.
That means a transient failure does not immediately force a fresh scanner sighting.
It also falls back from write-with-response to write-without-response when the bulb accepts the command but does not like the ACK path.
When Home Assistant shuts down, it now closes every cached BLE session first so bulbs are not left stuck in a connected state after a restart.
After the entry loads, it starts a tracked background warmup so an offline bulb
cannot block integration setup. Warmup has a 30-second timeout, is cancelled on
unload, and is immediately cancelled when a real light command arrives so the
user command always wins. It runs after Home Assistant restores the entity
state. If startup restore is enabled and the bulb
was on, the integration sends its remembered brightness and RGB color back to
the physical bulb; if it was off, it sends `close`. A normal turn-on also always
reapplies the remembered color, so a reconnect cannot leave the bulb white.
Brightness and RGB are stored as dedicated restore data, so HA retains them even
when its normal off-state attributes omit color values.

## Tests

The `tests/` folder covers protocol formatting, setup validation, config and
options flows, entity identity and availability, startup-task cancellation,
idle disconnect ordering, cached-handle cleanup, manifest safety, and
translation parity. Test-only dependencies are listed in
`requirements_test.txt`.

The integration also watches for a configured bulb to begin advertising after
its persistent BLE connection drops. This normally means the bulb lost power
and came back after an outage or flicker. It reconnects and reapplies Home
Assistant's desired state, including turning the bulb back off when HA had it
off. The bulb firmware still lights white before Bluetooth becomes available,
so software can shorten that flash but cannot prevent it completely.
The integration listens to the Bleak connection's explicit disconnect callback
as well as returning advertisements, avoiding the timing race from checking only
whether `is_connected` had updated yet.

## Notes

- The integration sends ASCII commands, not binary frames.
- If the bulb is off and you send a color change, the integration sends `open`
  first and then the color command.
- Autodiscovery is driven by a BLE advertised name starting with `M_light`.
  The FFE0 service is deliberately not sufficient
  by itself because many unrelated BLE UART devices advertise it.
- The bulb firmware does not provide a reliable state query. Home Assistant
  therefore marks the entity as assumed state and treats availability as the
  result of the most recent BLE communication.

## License

The integration source code is licensed under
[GPL-3.0-or-later](LICENSE). Distributed modified versions must remain
available under GPL-compatible terms.

The NORTH / North Connected Home icon and names are used only to identify
compatible products and are not licensed under the GPL. See [NOTICE.md](NOTICE.md)
for the artwork and trademark notice.
