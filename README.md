# Falcon for Home Assistant

A Home Assistant custom integration (`falcon`) for Falcon motorized window, shade, garage, and
gate openers. It talks to each device locally over a single WebSocket JSON-RPC 2.0 connection
(`ws://<device>/rpc`) and gets live push updates, with no cloud and no polling loop.

> **Status: alpha.** The integration is tested end to end against `FakeFalconServer`
> (`tests/fake_falcon.py`) on Home Assistant core 2026.2.3. Falcon firmware with JSON-RPC
> API v1 provides WebSocket `/rpc` with `NotifyStatus` / `NotifyFullStatus` / `NotifyEvent`, and
> the `_falcon._tcp` mDNS advertisement (`mac`, `fw`, `gen`, `model`, `rpc` TXT records),
> in **debug** builds. Production builds still compile those out until a later firmware
> change.

## Features

- **Local push** over one WebSocket per device, with a 5-minute `Falcon.GetStatus` watchdog that
  catches silent sockets.
- **Discovery** through Home Assistant zeroconf (`_falcon._tcp.local.`), plus an mDNS scan summary
  in the setup flow and manual add by IP address or hostname.
- **Resilient connection.** If the socket drops, entities stay available for a 10-second grace
  window, then go unavailable. The integration reconnects with backoff
  (1 s → 2 s → 5 s → 10 s → 30 s → 60 s). A failed startup puts the entry into Home Assistant's
  setup retry instead of failing it.
- **Device config changes** (`configChanged` event) refresh entities in place. If components were
  added or removed, the entry reloads.
- **Redacted diagnostics download.**

## Installation

### Manual (current)

1. Copy `custom_components/falcon/` from this repository into your Home Assistant
   `config/custom_components/` directory.
2. Restart Home Assistant.

Requires Home Assistant 2025.2.0 or newer. Tested on 2026.2.3.

### HACS

The repository already has the layout HACS expects (`hacs.json` at the root, one integration under
`custom_components/falcon/`, and a manifest with `documentation`, `issue_tracker`, `codeowners`,
and `version`). To install with HACS:
HACS → ⋮ → **Custom repositories** → paste `https://github.com/glenharris/falcon-ha`, type
**Integration** → download → restart Home Assistant.

## Real-device test

For a real Falcon on the LAN, install this integration on Home Assistant 2026.2.3 or newer on
the same network, then add Falcon in the Home Assistant UI. The firmware must be a **debug**
build with the sensors and motor enabled (not a production build).

## Setup

Go to **Settings → Devices & services → Add integration → Falcon**.

- **Automatic discovery:** Falcons that advertise `_falcon._tcp` show up as discovered. Confirm to
  add them. If a known device changes IP address, the entry updates itself and reloads.
- **mDNS summary:** the setup flow scans for 5 seconds and lists devices as **new**, **added**
  (already configured), or **removed** (configured but not seen on this scan). Removed is a
  notice only. Nothing is deleted. You can **Rescan**, open the **all discovered devices** table,
  or add a new device.
- **Manual:** enter a host or IP address (`http://` prefixes and paths are stripped) and a port
  (default `80`, range 1–65535). The device is checked with a single HTTP `POST /rpc`
  `Falcon.GetDeviceInfo` call.

**Identity.** Each device is identified by `Falcon.GetDeviceInfo` `id`, `falcon-<mac12>` (12
lower-case hex digits of the Wi-Fi MAC), with `mac` as the fallback. The config-entry
`unique_id` is that device id, `falcon-<mac12>` (the same string as the default MQTT device
id). Discovery derives it from TXT `mac` and manual add from
GetDeviceInfo, so both match the same entry. Entity unique_ids and device identifiers use the
upper-case MAC. At setup and on every reconnect the integration
checks, right after `Falcon.GetDeviceInfo` and before using anything else from the device, that
the device at the entry's host still has that id and an `api` version it supports (`1`). An
unsupported `api` stops setup with an error asking you to update the integration. `api` is the
only compatibility check: the board `model` (for example
`falcon-1`) is shown as the Home Assistant device model, and an unknown model on a supported
`api` is accepted. A `Falcon.GetDeviceInfo` with no `model` is treated as malformed and
refused. The TXT `model` key needs newer firmware than GetDeviceInfo `model`, and a TXT record
without `model` (older firmware) is still discovered. If a
reconnect finds a different or unidentifiable device, the entry keeps its previous state, goes
unavailable after the usual grace period, keeps retrying, logs one warning, and raises a repair
issue that clears when the right device answers again.

The entry is named after the device's configured name, `Falcon.GetConfig` `sys.name` (for example
"Kitchen Window"), falling back to `Falcon.GetDeviceInfo` `name`, then `Falcon <mac6>`.
Authentication (credentials step and reauth) is built and tested but turned off in v1
(`AUTH_ENABLED = False` in `const.py`) until the firmware supports auth.

## Entities

| Entity | Source | Notes |
| --- | --- | --- |
| Cover | `cover:N` | Open, close, and stop. Set position only when `posControl` is true (calibrated). The device class comes from `kind`: `window`, `garage`, `gate`, `shade`, and anything unknown → `window`. Attributes: `target_position`, `errors`, `driver_fault`, `calibration_status`. |
| Temperature sensor | `temperature:N.tC` | °C. Created only if the device reports it. |
| Humidity sensor | `humidity:N.rh` | %. Created only if the device reports it. |
| Calibrated binary sensor | `cover:N.posControl` | Diagnostic. On when the cover is calibrated (`posControl` true), off when not, unknown if the value is not a boolean. |

A sensor read error (`errors: ["read"]`) makes only that sensor unavailable. Cover commands that
fail (device unreachable, not calibrated, invalid position) show up as Home Assistant errors,
and the optimistic opening/closing state is cleared.

## Diagnostics

**Settings → Devices & services → Falcon → ⋮ → Download diagnostics** gives you the device info,
config, status, RPC method list, and coordinator state. Secrets are redacted by key name. That
covers snake/kebab/camelCase keys (`wifi.sta.key`, `ap_password`, `pin`, `apiKey`, `authToken`,
`wifiPassword`, `privateKey`, `passphrase`) and run-together lowercase keys (`apikey`,
`passcode`, `pincode`, `pwd`, `credentials`, `cookie`, `jwt`). It also covers SSIDs and any
object marked `"sensitive": true`. Flags like `authEn` (`auth_en`) and device metadata (model, MAC, firmware,
positions) are kept.

## Development

```bash
# Python 3.13+ (Home Assistant 2026.2 requires 3.13). The `ha` extra pins
# pytest-homeassistant-custom-component 0.13.316 (HA core 2026.2.3).
uv venv -p 3.13 .venv-ha        # use a uv-managed Python if your system Python lacks headers
VIRTUAL_ENV=.venv-ha uv pip install -e ".[dev,ha]"

.venv-ha/bin/ruff check .
.venv-ha/bin/ruff format --check .
.venv-ha/bin/pytest -v
```

`pyproject.toml` turns warnings into errors (`filterwarnings = ["error", ...]`). The only ignores
are narrow ones for warnings raised inside Home Assistant core's own dependencies. Without the
`ha` extra (for example on Python 3.12), the Home Assistant component tests skip themselves and
only the `aiofalcon`/utils unit tests run. CI (`.github/workflows/ci.yml`) runs both: a fast
3.12 lint + unit job, and a 3.13 Home Assistant component test job.

### Layout

- `custom_components/falcon/aiofalcon/`: async WebSocket JSON-RPC 2.0 client, HTTP probe, and
  device model (no Home Assistant imports)
- `custom_components/falcon/`: the integration (config flow, coordinator, cover, sensor and
  binary sensor entities, diagnostics)
- `tests/fake_falcon.py`: in-process fake Falcon WebSocket/HTTP JSON-RPC server with fault
  injection (`hang_methods`, `fail_methods`, `drop_clients()`)
- `tests/test_aiofalcon.py`, `tests/test_utils.py`: library and helper unit tests
- `tests/test_init.py`, `test_coordinator.py`, `test_entities.py`, `test_config_flow.py`,
  `test_diagnostics.py`: Home Assistant component tests

> Note: `pytest` already enforces strict warnings via `pyproject.toml`; passing `-W error` on the CLI overrides the narrow HA-core `http` ignore.
