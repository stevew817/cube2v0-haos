# Switching the EFR32MG12 between stock and an EZSP NCP

The EFR32MG12 can run either Futurehome's stock Zigbee coordinator or our EZSP NCP, for ZHA or Zigbee2MQTT. `cube_radio.py flash efr32mg12` switches it in either direction through the stock Futurehome bootloader, without SWD. Every switch below was tested on the hub.

Related docs:
- [original-radio-fw.md](original-radio-fw.md#zigbee): the stock firmware, its bootloader and DFU protocol.
- [efr32mg12/README.md](../../tools/radio/firmware/efr32mg12/README.md): how the NCP is built and configured.
- [radio-fw-investigation-method.md](radio-fw-investigation-method.md): how all this was worked out.

## The images

| Image | Where it comes from | Use |
|---|---|---|
| `gecko_ncp.gbl`, stock 1.15.3 (SHA-256 `a2c51db8…bee284`) | `/var/lib/futurehome/zigbee-ad/firmware/` on the stock rootfs. Not in this repo. | Going back to stock |
| `cube-ezsp-ncp.gbl` | `tools/radio/firmware/build.sh efr32mg12/ezsp-ncp` | Going to the NCP from stock or any other firmware. It erases NVM3 first. |
| `cube-ezsp-ncp-keep-nvm3.gbl` | Same build | Replacing one NCP build with another while keeping the Zigbee network |

## What the bootloader needs from an image

The bootloader is Gecko bootloader 1.7.0 with Futurehome's AA-framed front end, in its own flash region at `0x0FE10000`. Details are in [The bootloader and the chip](original-radio-fw.md#the-bootloader-and-the-chip). An image it accepts and boots:
- is linked at `0x0`, with the initial SP in RAM and the reset vector inside the image;
- is unsigned and unencrypted. The bootloader enforces neither signatures nor secure boot, and accepts images Futurehome didn't build;
- has an `ApplicationProperties_t` with major version 1 and `signatureType` 0, or none at all;
- uses only GBL tags the 1.7.0 parser knows. `HEADER_V3`, `APPLICATION`, `PROG`, `ERASEPROG` and `END` are fine. `PROG_LZ4`, `PROG_LZMA`, `VERSION_DEPENDENCY` and certificates are not.

`tools/radio/firmware/gbl.py create` writes GBLs that way, and refuses an image that would fail these checks.

A malformed or erased application keeps the chip in the bootloader, where it can be flashed again. Only an application that passes these checks but then hangs can strand the chip. That is why every firmware we put on it needs the escape hatch below.

## Getting into the bootloader

The bootloader reads no pin at reset. It stays in the bootloader only in three cases:
- after a system reset with the Gecko reset cause `0xF00F0202` in the first word of RAM;
- when the application is erased;
- when the application fails verification.

So every way in goes through the running firmware, which writes that word and resets: Gecko's `bootloader_rebootAndInstall()`.

| Firmware on the chip | Way in |
|---|---|
| Stock | Command `0x0006` (`SoC Booloader start`) |
| EZSP NCP | EZSP `launchStandaloneBootloader` (`0x008F`) with mode 1. Gecko SDK 4.4 answers success to mode 0 but only resets for a nonzero mode. The command also checks that a bootloader with the COMMUNICATION capability is present, and this one has it. |
| Our OpenThread RCP | Spinel `RESET` with type `BOOTLOADER` (3), at 460800 baud. See [updating-to-thread-RCP.md](updating-to-thread-RCP.md). |
| Our NCP or RCP, hung or silent | The PA4 escape hatch |
| Erased or invalid application | Already in the bootloader |

**The escape hatch.** PA4 is wired to the SoC's GPIO1_A3, and to nothing else. The `main()` of every firmware we build for this chip checks it before any initialisation ([`cube_escape_hatch.c`](../../tools/radio/firmware/efr32mg12/common/cube_escape_hatch.c)):
1. It enables PA4 with a pull-up and waits 2 ms.
2. If PA4 is high, which it is whenever the host leaves GPIO1_A3 alone, the firmware boots normally.
3. If PA4 stays low for 50 ms, it calls `bootloader_rebootAndInstall()`.

To use it from the host:
1. Drive GPIO1_A3 low.
2. Pulse nRESET (GPIO1_A0).
3. Keep GPIO1_A3 low for about 2 s.
4. Release it.

**In the bootloader**, ping answers `0x98`. Command `0x0009` starts the application, and so does a plain nRESET pulse, since a pin reset is not a bootload request.

`cube_radio.py` tries these in order: the stock command, then EZSP, then Spinel, then the escape hatch. `cube_radio.py bootloader efr32mg12 [--via hatch]` enters the bootloader without flashing. See the [radio tools README](../../tools/radio/README.md).

## Switching

All commands run on the hub, as in the [radio tools README](../../tools/radio/README.md). Stop ZHA or Zigbee2MQTT first, so the port is free.

| From → to | Command | Time |
|---|---|---|
| Stock → NCP | `cube_radio.py flash efr32mg12 cube-ezsp-ncp.gbl` | About 53 s |
| NCP → stock | `cube_radio.py flash efr32mg12 gecko_ncp.gbl` | About 59 s |
| NCP → newer NCP, keeping the network | `cube_radio.py flash efr32mg12 cube-ezsp-ncp-keep-nvm3.gbl` | About 50 s |
| Hung NCP → anything | `cube_radio.py flash efr32mg12 IMAGE.gbl`. It falls back to the escape hatch by itself. | |

Switching between stock and the NCP loses the Zigbee network stored on the chip:
- the NCP's GBL erases NVM3;
- the stock firmware doesn't pick up a network from the NCP's data.

Back up the network from ZHA or Zigbee2MQTT before switching. For the stock firmware, use `cube_radio.py nvm-backup`, and `flash --nvm3` to go back ([NVM backups](../../tools/radio/README.md#nvm-backups)).

## Leftover NVM3 data

Any firmware that uses NVM3 must not be flashed on top of another firmware's NVM3 data without clearing it. The NVM3 area is `0xF7000`–`0x100000` for both stock and the NCP.

A GBL flash erases only the pages the GBL writes. A flash dump confirmed this: after a flash, the unused rest of the last written page read `FF`, while pages beyond the image still held the old code and NVM3. So the stock firmware's NVM3 objects survive a plain NCP flash.

Gecko SDK 4.4's token manager then asserts in `sl_token_init` (`sl_token_manager.c:278`), because there are more objects than its default 200-entry NVM3 cache can index. The fault handler resets, and the chip loops: assert, fault, reset. That happens inside `sl_system_init()`. The first NCP image checked the escape hatch only after that, so the hatch never ran, and the chip had to be recovered over SWD ([mg12-swd-recovery.md](mg12-swd-recovery.md)).

The fix is in the GBL. There is no erase tag among the original four, so `cube-ezsp-ncp.gbl` starts with a `PROG` tag of `0xFF` bytes over the NVM3 area. The bootloader erases each page before writing it, and writing `0xFF` changes nothing, so the area ends up erased. The build takes the range from the ELF's `linker_nvm_begin` and `linker_nvm_end`.

The stock firmware copes with the NCP's NVM3 data in the other direction, so its GBL needs no such tag.

## Requirements for any other MG12 firmware

These apply to anything else put on this chip. The OpenThread RCP ([updating-to-thread-RCP.md](updating-to-thread-RCP.md)) follows them:
- **Check the escape hatch first.** Check PA4 as the first thing in `main()`, using only registers and a busy-wait, before any SDK initialisation. Prove it on hardware early.
- **Answer the firmware's own bootloader request.** Handle it, for example an EZSP or Spinel bootloader reset, with `bootloader_rebootAndInstall()` or the equivalent reset cause.
- **Build the GBL with `gbl.py create`.** Use `--erase` over the firmware's NVM3 range.
- **Use the board settings.** Use the settings in the [chip README](../../tools/radio/firmware/efr32mg12/README.md):
  - USART0 pins and locations, with RTS/CTS;
  - HFXO 38.4 MHz with the `MFG_CTUNE` token;
  - DC-DC on.
- **Teach `cube_radio.py` to detect it and request the bootloader,** so `flash` works from it.

## Tested on the hub

| Step | Result |
|---|---|
| Stock 1.15.3 → NCP (NVM3-erasing GBL) | Accepted. `detect` reports EZSP protocol 13 with stack version "7.5.0.0 build 0"; Gecko SDK 4.4.6 reports 7.5.0.0, not 7.4.x. bellows agrees. |
| NCP → bootloader through EZSP | Ping `0x98` |
| Bootloader → stock 1.15.3 | Stock runs on top of the NCP's NVM3 data |
| Stock → NCP again, then into the bootloader through the escape hatch | Ping `0x98`; a plain nRESET afterwards starts the NCP |
| NCP → newer NCP (keep-NVM3 GBL), entered through EZSP from a build with the watchdog on | DFU completed, so the watchdog does not carry over into the bootloader |
| NVM reader → bootloader with `0x0006`, and through the escape hatch | Ping `0x98` both times |
| Random 36 KB written to NVM3 with `--nvm3`, read back with the reader | Identical |
| Stock 1.15.3 → `nvm-backup` → NCP → stock with `--nvm3` → `nvm-backup` | Stock runs. The second backup differs from the first in 2 bytes, which read `FF` in the first. The stock firmware had booted in between. |

Not tested yet: a stock NVM3 backup that holds a formed Zigbee network (the one above had none), ZHA or Zigbee2MQTT with a real network, and the watchdog firing on a real hang.
