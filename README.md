# WaveAlert360

WaveAlert360 is an open-source coastal hazard warning system.

## Versions

| Version | Hardware | Status | Location |
| --- | --- | --- | --- |
| V1 | Raspberry Pi Zero 2 W | Archived prototype | [v1](v1/README.md) |
| V2 | Seeed Studio EdgeBox ESP-100, ESP32-S3 | Industrial edition under development; not production-ready | [v2-edgebox branch](https://github.com/prasannapad/wavealert360/tree/v2-edgebox/firmware/WaveAlert360) |

## V1: Raspberry Pi prototype

The complete previous implementation, including its device software, Azure
services, updater, documentation, and assets, is preserved under `v1/`.
GitHub funding metadata and repository ignore rules remain at the repository root.

The tag [`v1.0.0-prototype`](https://github.com/prasannapad/wavealert360/tree/v1.0.0-prototype)
preserves the original repository layout before this reorganization.

For an existing Raspberry Pi installation, use the tagged version and its
original deployment instructions. Do not allow a V1 installation's auto-updater
to follow the reorganized `main` branch: its paths and sparse-checkout assumptions
have changed. The files under `v1/` are an archive, not a migrated deployment.

See the [original README](v1/README.md) for the project's background, prototype
architecture, and contribution information.

## V2: Industrial EdgeBox edition

The development Azure backend and authenticated portal are under
[`backend`](backend/README.md), [`portal`](portal/) and [`infra`](infra/).
They provide tenant/site/device management and read-only NWS observations.
Live warning control is disabled; the current EdgeBox bench firmware is not
connected to the backend.

Run the application release checks with
`backend\.venv\Scripts\python.exe tools\verify.py --environment .azure\dev.json`.
The [verification guide](backend/README.md#verification) describes the disposable
SQL/browser suites, 95% per-file coverage floors and deployment gate.

V2 development takes place on `v2-edgebox`, with embedded firmware under
`firmware/WaveAlert360/`. The initial project uses PlatformIO CLI and the Arduino
framework; Arduino IDE is not required.

The initial firmware is a bench test: it initializes DO0 to OFF, then commands it
ON and OFF at three-second intervals with serial logging. It is not a deployed
beach-warning application. Networking, OTA updates, operational safety, and
production validation remain future development.

Uploading the bench-test firmware starts output switching. Do not upload or
connect loads without an explicit hardware-safety decision.
