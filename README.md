# Ambilight Hue Sync for Home Assistant

[![Tests](https://github.com/TheVosh/ha-ambilight-hue-sync/actions/workflows/tests.yaml/badge.svg)](https://github.com/TheVosh/ha-ambilight-hue-sync/actions/workflows/tests.yaml)
[![HACS](https://github.com/TheVosh/ha-ambilight-hue-sync/actions/workflows/hacs.yaml/badge.svg)](https://github.com/TheVosh/ha-ambilight-hue-sync/actions/workflows/hacs.yaml)
[![Hassfest](https://github.com/TheVosh/ha-ambilight-hue-sync/actions/workflows/hassfest.yaml/badge.svg)](https://github.com/TheVosh/ha-ambilight-hue-sync/actions/workflows/hassfest.yaml)
[![Release](https://img.shields.io/github/v/release/TheVosh/ha-ambilight-hue-sync?sort=semver)](https://github.com/TheVosh/ha-ambilight-hue-sync/releases)

Synchronize a Philips TV's Ambilight with a physical Philips Hue Entertainment Area through
Home Assistant.

```text
Philips Ambilight TV
        ↓ JointSpace API
Home Assistant
        ↓ native Hue Entertainment streaming
Physical Philips Hue Bridge
        ↓
Hue Entertainment Area
```

This is the primary supported architecture. Some newer Philips TVs no longer expose the
traditional **Ambilight+Hue** pairing workflow, even though their JointSpace API still provides
live Ambilight measurements. Ambilight Hue Sync restores that capability through Home Assistant.

The inherited Hue-bridge emulation and Home Assistant light output remain available for compatible
setups, but they are secondary to the JointSpace → physical Hue Bridge path.

## Highlights

- Reads live Ambilight colors from `/ambilight/measured` with authenticated JointSpace requests.
- Discovers the TV's actual edge layout from `/ambilight/topology`.
- Streams natively to a selected physical Hue Entertainment Area.
- Optionally mirrors selected Hue positions to Govee LAN and Tuya Local lights, with guided configuration and independent sync-start power options.
- Maps every Hue channel automatically or to an explicit TV-relative position.
- Provides a compact **Ambilight Hue Sync** light entity for power and intensity.
- Works with Home Assistant's HomeKit Bridge as one power-and-brightness accessory.
- Handles inactivity, reconnects, unload/reload, Hue authorization, and deferred output setup.
- Exposes redacted diagnostics and HA-native connection/status entities.
- Preserves inherited HueStream, virtual bridge, HA-light, pause, release, and watchdog support.

## Architecture

```mermaid
flowchart LR
    subgraph Inputs[Input backends]
        JS[Philips JointSpace\nprimary]
        HS[HueStream / virtual Hue Bridge\ninherited]
    end

    Control[Ambilight Hue Sync\nruntime control and mapping]

    subgraph Outputs[Output backends]
        Hue[Physical Hue Bridge\nEntertainment Area · primary]
        HALights[Home Assistant-managed lights\ninherited]
    end

    JS --> Control
    HS --> Control
    Control --> Hue
    Control --> HALights
```

### Input backends

- **Philips JointSpace** — primary input for newer Philips Ambilight TVs. It polls measured
  Ambilight values over the local HTTPS API with scoped Digest authentication.
- **HueStream / bridge emulation** — inherited input for TVs that still support the traditional
  Ambilight+Hue bridge-pairing workflow.

### Output backends

- **Physical Philips Hue Bridge** — primary output. Frames are sent to the selected Entertainment
  Area using native Hue Entertainment credentials and DTLS streaming.
- **Home Assistant-managed lights** — inherited output for HA/ZHA light entities, using a
  coalescing drain loop appropriate for Zigbee throughput.

## Home Assistant controls

The integration creates a compact control surface automatically:

- **Ambilight Hue Sync** (`light.ambilight_hue_sync`) — power enables or disables actual
  synchronization; brightness controls global sync intensity.
- **Connected** (`binary_sensor.hue_entertainment_bridge_connected`) — whether the configured
  output session is established.
- **Status** (`sensor.hue_entertainment_bridge_status`) — reports `disabled`, `idle`,
  `connecting`, `streaming`, `classic`, `paused`, `releasing`, or `error`.

Turning the light entity off stops the active output session and prevents JointSpace frames from
starting it again. Turning it on lets the next valid frame resume normal automatic operation.
Power and intensity survive Home Assistant restarts and integration reloads.

For Apple Home, expose only **Ambilight Hue Sync** through Home Assistant's HomeKit Bridge to get
one accessory with Power and Brightness. No HomeKit-specific helper entities are required.

## Requirements

For the primary JointSpace → physical Hue Bridge path:

- Home Assistant 2024.11 or newer
- A Philips Ambilight TV with a reachable JointSpace API
- JointSpace API credentials, version, port, and appropriate TLS verification setting
- A physical Philips Hue Bridge with an Entertainment Area created in the Hue app
- Local network reachability from Home Assistant to both devices

The virtual bridge path additionally requires the TV to reach Home Assistant on TCP port 80 and
UDP port 2100. See [Port conflicts](docs/port-conflicts.md).

## Installation

### HACS custom repository

Until this independent project is listed in HACS defaults:

1. Open HACS and select **Integrations**.
2. Open the three-dot menu and select **Custom repositories**.
3. Add `https://github.com/TheVosh/ha-ambilight-hue-sync` as an **Integration** repository.
4. Install **Ambilight Hue Sync for Home Assistant**.
5. Restart Home Assistant.

### Manual installation

1. Copy `custom_components/ambilight_hue_sync/` into your Home Assistant configuration directory.
2. Restart Home Assistant.
3. Add **Ambilight Hue Sync** from **Settings → Devices & services**.

## Primary setup: JointSpace to physical Hue

1. Create an Entertainment Area in the Philips Hue app.
2. In Home Assistant, add **Ambilight Hue Sync**.
3. Select **Philips JointSpace Ambilight API** as the TV input.
4. Enter the TV address, JointSpace credentials, API version, port, and TLS preference.
5. Select an existing Home Assistant Hue Bridge or enter its address manually.
6. Press the physical Hue Bridge link button and authorize once.
7. Select the Entertainment Area and review its per-channel Ambilight mapping.

Setup validates the TV topology and the returned Hue Entertainment credentials before marking the
output configured. Hue authorization may also be deferred and completed later from **Configure**
without re-entering the TV credentials.

### Channel mapping

Available mappings are:

- `auto`
- `top`, `bottom`
- `left_top`, `left_middle`, `left_bottom`
- `right_top`, `right_middle`, `right_bottom`

`auto` uses the Hue Entertainment Area coordinates. A manual mapping overrides the automatic
choice. `top` and `bottom` average all available zones on that edge; side segments resolve against
the configured edge orientation/reversal.

## Configuration and diagnostics

Open **Configure** on the integration card to manage sections independently:

- TV / JointSpace connection
- Philips Hue Bridge and explicit reauthorization
- Entertainment Area
- Ambilight channel mapping and edge reversal
- Performance, brightness, saturation, and inactivity settings
- Inherited virtual-bridge and Home Assistant-light options where applicable

Changing one section preserves unrelated TV and Hue credentials. Opening Configure never starts
Hue pairing automatically.

Download diagnostics from the integration card for sanitized runtime state. TV passwords, Hue
application keys, Hue client keys, tokens, PSKs, and authorization data are recursively redacted.

## Pause, resume, and release

The inherited services remain stable for existing automations:

- `ambilight_hue_sync.pause`
- `ambilight_hue_sync.resume`
- `ambilight_hue_sync.release`

The actions have the same behavior; their domain changed in 2.0. See [Pause and release](docs/pause-release.md) for the
complete contract and examples.

## Upgrading from 1.x

Version 2.0 uses the Home Assistant domain `ambilight_hue_sync`. It no longer
overwrites `83noit/ha-hue-entertainment` at installation. If both integrations
run a virtual bridge, check for [network port conflicts](docs/port-conflicts.md).

Home Assistant does not carry a config entry to a different domain automatically.
Before upgrading, make a Home Assistant backup and note the TV, backend, and
channel mapping settings. Only remove the old entry/folder if it belongs to
**this** project, not the upstream integration.

1. Disable the old **Ambilight Hue Sync** entry so it no longer claims the ports.
2. Install 2.0+ through HACS, or copy `custom_components/ambilight_hue_sync/`
   to your Home Assistant configuration directory. Restart Home Assistant.
3. Add **Ambilight Hue Sync** under **Settings → Devices & services** and select
   **Migrate existing Ambilight Hue Sync 1.x setup**. This option is only offered
   when a single disabled entry from this repository is found. It carries over
   settings, pairings and existing Ambilight entity IDs. If legacy files have
   already been removed, add the integration manually instead.
4. Update automations and scripts using `hue_entertainment.pause`,
   `hue_entertainment.resume`, or `hue_entertainment.release` to use
   `ambilight_hue_sync`. Check dashboards and automations for entity IDs; the
   new entities can have different IDs if the old ones still exist.
5. Verify the setup, then remove the disabled 1.x entry and any old component
   folder left by a manual install. Leave the upstream integration alone.
   Restart Home Assistant again if you removed a component folder.

## Inherited functionality and attribution

Ambilight Hue Sync is based on the MIT-licensed
[`83noit/ha-hue-entertainment`](https://github.com/83noit/ha-hue-entertainment) project. The
original project focuses on emulating a Hue Bridge so an Ambilight TV can drive Home
Assistant-managed Zigbee lights.

This codebase evolved into a separate project because its primary architecture is now JointSpace
input routed to a physical Hue Bridge Entertainment Area. The original virtual-bridge functionality
is retained for compatibility and remains useful as a secondary mode.

This independent project is not affiliated with, endorsed by, or an official product of Philips,
Signify, Home Assistant, or the original project maintainer. Philips, Hue, Ambilight, HomeKit, and
other trademarks belong to their respective owners.

## Project priorities

1. JointSpace → physical Hue Bridge stability
2. Home Assistant control entities
3. HomeKit-friendly controls
4. Robust reconnect and lifecycle behavior
5. Entertainment Area and channel mapping
6. Diagnostics and observability
7. Configuration UX
8. Optional support for inherited backends

Upstream merge compatibility is no longer a project priority.

## Troubleshooting

Enable sanitized debug logging:

```yaml
logger:
  default: warning
  logs:
    custom_components.ambilight_hue_sync: debug
    custom_components.ambilight_hue_sync.jointspace: debug
```

For JointSpace failures, verify TV credentials, API version, port, TLS behavior, and topology
support. For Hue failures, verify bridge reachability, press the link button only when explicitly
reauthorizing, and confirm that an Entertainment Area exists.

Never include TV credentials, Hue application keys, client keys, or unredacted diagnostics in an
issue. Report problems at
[`TheVosh/ha-ambilight-hue-sync`](https://github.com/TheVosh/ha-ambilight-hue-sync/issues).

## License

MIT. See [LICENSE](LICENSE). The original copyright and license notice remain preserved.

### Govee TV mirroring over the local network

With **Philips JointSpace** input and a configured **physical Hue Entertainment Area**, open the integration's **Configure → Govee LAN**. In the Govee Home app, enable **LAN Control** for the target light and turn it on. Choose **Find devices on local network**, select the model/IP that matches your device, then select the same physical lamp's color-capable Home Assistant entity and an existing Hue position as its TV color source. If Home Assistant's built-in **Govee lights local** integration already knows the device, its results and matching entity are reused. The wizard also reuses matched LAN devices from the supported community Govee Cloud Integration (currently tested with version 2026.8.6), including a read-only status check through that integration’s existing LAN listener.

If discovery cannot cross your network/VLAN, choose **Enter IP address manually**. Use the private IPv4 address from your router. Setup checks the lamp's LAN status without turning it on or changing its color. A DHCP reservation prevents the address from changing later. With a separate LAN listener, UDP 4001–4003 must be reachable and UDP 4002 must not be held by another process on Home Assistant. No Govee account or cloud API is used for TV color updates.

This feature controls **one Govee controller** as one color; it does not offer segment streaming. The linked entity is used for existing on/off state and static-scene restoration, so select the exact same physical lamp. The blue gain defaults to **1.0** (unchanged); **0.9** is a modestly warmer result. Use **Disable mirroring** to remove only Govee from TV sync. Existing manual settings remain valid and can still be accessed under **Performance**. Philips Hue output and the original Home Assistant or Apple Home scene definitions are unchanged.

### Tuya Local TV mirroring and automatic power

For the same JointSpace-to-Hue configuration, install Tuya Local and configure up to three color-capable light entities. Under **Configure → Tuya Local**, select the light entities and the Hue TV colour position they should mirror. Clear the selection to disable it. The original advanced settings remain available under **Performance**. Tuya cloud entities are not accepted. Color updates are coalesced and use the local integration; brightness is set to 100% during synchronization.

Enable **Turn on Govee when sync starts** or **Turn on Tuya lights when sync starts** independently. Both options default to off for backward compatibility. If enabled, off lights turn on once after the native Hue session connects; no periodic power commands are sent. Manual off is respected until the next session. Current static color and brightness are restored when streaming ends unless changed manually; the auto-power option does not force the lights off at stream end. Use your normal room-off scene as before.
