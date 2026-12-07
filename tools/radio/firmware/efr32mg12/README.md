# EFR32MG12 firmware

The Cube-2v0-EU's Zigbee/Thread radio: an EFR32MG12P432F1024IM48 behind the
CP2102N USB-to-UART bridge.

The board facts below come from measurements on the hub. Details and method
are in [`docs/ai/original-radio-fw.md`](../../../../docs/ai/original-radio-fw.md).
Switching between stock and our firmware, and what any firmware for this chip
must provide, is in
[`docs/ai/updating-to-zigbee-EZSP-NCP.md`](../../../../docs/ai/updating-to-zigbee-EZSP-NCP.md).

| Item | Value |
|---|---|
| UART | USART0: TX PA0 and RX PA1 (loc 0), CTS PA2 (loc 30, driven by the CP2102N's RTS), RTS PD15 (loc 18, drives the CP2102N's CTS) |
| Clocks | HFXO 38.4 MHz. CTUNE is in the `MFG_CTUNE` token at `0x0FE00100` (`0x014C`). LF clocks come from LFRCO. |
| Power | DC-DC on (DCDCTODVDD, low-noise mode), as the stock firmware runs it. Even so, the chip's ADC reads AVDD, DVDD, IOVDD and PAVDD all at 3.34 V, with DECOUPLE at 1.22 V and VSS at 0 as checks. So the board feeds DVDD from 3.3 V, not from the DC-DC. |
| PA supply | PAVDD is 3.3 V, so the 2.4 GHz high-power PA can reach about +19 dBm, and `SL_RAIL_UTIL_PA_VOLTAGE_MV` is 3300. The stock firmware picks its PA curve for 1.8 V whenever the DC-DC is on, so its dBm values don't match this board. |
| Bootloader | Gecko bootloader 1.7.0 with Futurehome's AA-framed front end. The application is linked at `0x0`. |
| Other pins | PA4 goes to the SoC's GPIO1_A3 through R154; the escape hatch uses it. Every other pin is unconnected. |

## Projects

### `ezsp-ncp`

This is an EZSP NCP over UART with hardware flow control, for ZHA or
Zigbee2MQTT. It is based on Gecko SDK 4.4's `ncp-uart-hw` sample. Build it
with:

```bash
tools/radio/firmware/build.sh efr32mg12/ezsp-ncp
```

The build writes two GBLs. Flash `cube-ezsp-ncp.gbl` when coming from stock or
any other firmware: it erases NVM3 (`0xF7000`–`0x100000`) first. Without that,
the stock firmware's NVM3 objects overflow the NCP's NVM3 cache, and the NCP
asserts in `sl_token_init` on every boot. Use `cube-ezsp-ncp-keep-nvm3.gbl` only
to replace one NCP build with another and keep the Zigbee network.

Tested on the hub: stock, NCP, stock, NCP, then hatch.

**Settings beyond the sample.** EmberZNet 7.4 fixes its table sizes at build
time. When bellows asks for more over EZSP, the NCP refuses with
`OUT_OF_MEMORY` or `INVALID_VALUE`, and the sample's defaults stay. The values
below follow Nabu Casa's Gecko SDK 4.4.6 NCP builds
(`NabuCasa/silabs-firmware-builder`, before its move to Simplicity SDK). They
were read back from the chip over EZSP:

| Setting | Sample default | Here |
|---|---|---|
| Source route table | 7 | 200 |
| Route table | 16 | 250, set as `-D` because it has no config header |
| Multicast table (groups) | 8 | 26, set as `-D` because it has no config header |
| Address table | 12 | 32 |
| Neighbor table | 16 | 26, the maximum |
| APS unicast messages in flight | 10 | 32 |
| Broadcast table | 15 | 64 |
| Children, binding table, key table, packet buffers | | 32, 32, 12, 255 |
| UART receive buffer | 32 bytes | 512 bytes. Nabu Casa's sticks lost data during Zigbee2MQTT OTA at 32 bytes. |
| Watchdog | off | On, 2 s. The Zigbee tick pets it on every main-loop pass. |

**XNCP.** [`ezsp-ncp/cube_xncp.c`](ezsp-ncp/cube_xncp.c) answers the custom
EZSP commands that bellows (ZHA) understands. It reports:
- manufacturer "Futurehome" and board "Cube-2v0-EU";
- a build string, `cube-ezsp-ncp` plus the repo's `git describe`;
- hardware flow control;
- the chip's RAM size and part number;
- route-table reads and writes, so bellows can save routes in its backups and
  restore them after a reset.

It does not implement:
- manual source routes or the combined unicast; bellows leaves manual source
  routing off by default;
- TX power per country;
- LED control;
- the "member of all groups" mode, which Nabu Casa withdrew.

Its way back into the bootloader is EZSP `launchStandaloneBootloader`
(`0x008F`) with mode 1; Gecko SDK 4.4 ignores mode 0. The escape hatch below
works as well.

- **EZSP `launchStandaloneBootloader`** (`0x008F`) with mode 1. Gecko SDK 4.4
  ignores mode 0.
- **Escape hatch.** If the host holds PA4 low (GPIO1_A3 on the SoC side)
  across a reset, the NCP reboots into the bootloader. The check is the first
  thing in `main()`, before any initialisation, so it works even if the SDK's
  init or EZSP would hang. PA4 is pulled up
  only during the check, so it reads high unless the host drives it. See
  [`common/cube_escape_hatch.c`](common/cube_escape_hatch.c).

Either way the chip ends up in the Futurehome bootloader (ping answers
`0x98`), and `cube_radio.py flash` can flash it from there.

### `nvm-reader`

A 5 KB bare-metal image that `cube_radio.py nvm-backup efr32mg12` puts on the
chip to read the NVM3 area. It has no radio code and no code that writes flash.
A GBL flash erases only the pages it writes, so this image at `0x0` leaves NVM3
as the previous firmware left it.

It speaks the Futurehome AA framing at 115200 baud without flow control. It
reads only `0xF7000`–`0x100000`. Both ways back into the bootloader work:
Futurehome command `0x0006`, and the escape hatch, which is checked before the
UART is set up.

### `ot-rcp`

This is an OpenThread RCP: an 802.15.4 radio that the host drives over Spinel,
on the same UART with hardware flow control. With the OpenThread Border Router
add-on it makes Home Assistant a Thread border router, which Matter-over-Thread
devices need. It is based on Gecko SDK 4.4's `ot-rcp` sample (OpenThread
`2.4.6.0_GitHub-bdb394eb3`, RCP API version 11). Build it with:

```bash
tools/radio/firmware/build.sh efr32mg12/ot-rcp
```

The chip runs either the RCP or the EZSP NCP, not both. Flash
`cube-ot-rcp.gbl`. Its NVM3 area is the same as the NCP's and it erases it as
well, so another firmware's leftovers can't stop it at boot.

**Settings beyond the sample.** Most follow Nabu Casa's Gecko SDK 4.4 RCP
builds:

| Setting | Sample default | Here |
|---|---|---|
| UART | 115200 baud | 460800 baud, the add-on's default. RTS/CTS as in the sample. |
| Default TX power | 0 dBm | 10 dBm. The host can change it over Spinel until the next reset. |
| `OPENTHREAD_CONFIG_PLATFORM_BOOTLOADER_MODE_ENABLE` | Meant to be on with `bootloader_interface`, but off: Gecko SDK 4.4.6's `openthread-core-efr32-config.h` tests the component catalog macro without including the catalog | 1, set as `-D`, so Spinel `RESET` with type `BOOTLOADER` calls `bootloader_rebootAndInstall()` |

`main.c` and `app.c` are our own. `app.c` creates the single OpenThread
instance, starts the Spinel side, and runs OpenThread's tasklets and drivers
in the main loop, as the sample does.

Its way back into the bootloader is Spinel `RESET` with type `BOOTLOADER` (3).
The escape hatch below works as well.

Tested on the hub: NCP to RCP, then into the bootloader through Spinel and
through the escape hatch. Over Spinel, the RCP accepts 10, 13 and 20 dBm, and
reads back 15 for 16. The OpenThread Border Router add-on's `otbr-agent`
(stable and beta) accepts it: its OpenThread is at RCP API 12 and takes RCPs
from 4 up. Not tested yet: a Thread network with real devices, and real RF
range at any power.

## Escape hatch

Every firmware here checks it. If the host holds PA4 low (GPIO1_A3 on the SoC
side) across a reset, the firmware reboots into the bootloader. The check is
the first thing in `main()`, before any initialisation, so it works even if
the SDK's init or the firmware's protocol would hang. PA4 is pulled up only
during the check, so it reads high unless the host drives it. The code is in
[`common/cube_escape_hatch.c`](common/cube_escape_hatch.c), shared by all
projects (see [How a build works](../README.md#how-a-build-works)).

Either way into the bootloader, the chip ends up in the Futurehome bootloader
(ping answers `0x98`), and `cube_radio.py flash` can flash it from there.
