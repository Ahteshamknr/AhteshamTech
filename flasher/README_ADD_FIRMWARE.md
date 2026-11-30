# How to Add New ESP32 Firmware to the Web Flasher

The `/flasher/` page is completely data-driven using `flasher/firmwares.json`. You do **not** need to edit any HTML or JavaScript to add future firmwares or update their wiring diagrams.

## 1. Export Compiled Binaries from Arduino IDE / CLI
Compile your sketch with Arduino IDE (**Sketch -> Export Compiled Binary**) or `arduino-cli`:
```powershell
arduino-cli compile --fqbn esp32:esp32:esp32doit-devkit-v1 --export-binaries "YourSketch"
```
Place the `.bin` files inside a new folder:
```text
flasher/binaries/<your-firmware-id>/
  ├── bootloader.bin   (offset 0x1000)
  ├── partitions.bin   (offset 0x8000)
  ├── boot_app0.bin    (offset 0xe000)
  └── firmware.bin     (offset 0x10000)
```
*(Or if you generate a single merged `.bin`, put 1 entry in `parts` at address `"0x0"`.)*

## 2. Add an Entry in `flasher/firmwares.json`
Append a new object to `"firmwares": [ ... ]`:
```json
{
  "id": "my-new-project-v1",
  "name": "My New ESP32 Project",
  "shortName": "New Project v1.0",
  "version": "v1.0.0",
  "badge": "New Release",
  "badgeType": "live",
  "chip": "ESP32 DevKit V1 (30-Pin)",
  "flashMode": "dio",
  "flashFreq": "40m",
  "flashSize": "4MB",
  "defaultBaud": 921600,
  "monitorBaud": 115200,
  "summary": "Short description of what this firmware controls.",
  "highlights": ["Feature 1", "Feature 2"],
  "defaults": {
    "apSsid": "AhteshamTech-Device",
    "apPass": "ahtesham1234",
    "apIp": "192.168.4.1",
    "mdns": "http://mydevice.local"
  },
  "youtubeUrl": "https://www.youtube.com/@Ahtesham_Tech",
  "parts": [
    { "label": "Bootloader", "address": "0x1000",  "path": "./binaries/my-new-project-v1/bootloader.bin" },
    { "label": "Partitions", "address": "0x8000",  "path": "./binaries/my-new-project-v1/partitions.bin" },
    { "label": "Boot App0",  "address": "0xe000",  "path": "./binaries/my-new-project-v1/boot_app0.bin" },
    { "label": "Firmware",   "address": "0x10000", "path": "./binaries/my-new-project-v1/firmware.bin" }
  ],
  "wiring": {
    "warnings": ["Important power or pin safety warning."],
    "pinoutAscii": "Optional ASCII pinout diagram...",
    "groups": [
      {
        "title": "Main Connections",
        "subtitle": "Optional subtitle",
        "columns": ["Component", "Pin", "ESP32 GPIO"],
        "rows": [
          ["Relay 1", "IN1", "GPIO 23"]
        ]
      }
    ],
    "notes": ["Additional setup note."]
  }
}
```

Whenever a user selects that firmware on `https://ahteshamtech.com/flasher/` (or opens `https://ahteshamtech.com/flasher/?fw=my-new-project-v1`), **only** that firmware's wiring tables, warnings, binaries, and default Hotspot/mDNS info are displayed.
