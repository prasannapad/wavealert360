# WaveAlert360 V2 firmware

Initial bench-test firmware for the Seeed Studio EdgeBox ESP-100 (ESP32-S3).
This is the industrial edition's starting point, not production-ready firmware.

## Build with PlatformIO CLI

From this directory:

```powershell
pio run -e edgebox-esp-100
```

The project uses the official `edgebox-esp-100` board and Arduino framework.
Arduino IDE is not required.

## Behavior and safety

- Initializes DO0 to LOW (OFF) at application startup.
- Waits three seconds, then alternates HIGH (ON) and LOW (OFF) every three seconds.
- Logs commanded states over UART0 at 115200 baud.
- Changes only DO0; logs do not confirm the physical light's state.

DO0 maps to GPIO40 according to the
[Seeed hardware documentation](https://wiki.seeedstudio.com/Edgebox-ESP-100-Arduino/).
The source also checks this mapping at compile time.

Do not upload this firmware or connect loads without explicit approval and a
hardware-safety review: uploading starts output switching.

The configuration uses Arduino's default 16 MB partition layout. An existing
controller may have a different layout; inspect and back up its flash and review
partition compatibility before uploading. A serial-only, output-OFF bring-up
test should precede live warning-light tests.

Wi-Fi, OTA, cloud integration, and production warning logic are not implemented.
