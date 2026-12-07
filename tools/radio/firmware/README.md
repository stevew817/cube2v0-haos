# Radio firmware builds

Firmware built from source for the Cube-2v0-EU's three radio chips. Flash the
result with `cube_radio.py flash` ([../README.md](../README.md)).

This folder holds the build infrastructure shared by all chips. Each chip has
its own subfolder, and each firmware project lives one level below that:

| Chip | Project | Firmware |
|---|---|---|
| EFR32MG12 | [`efr32mg12/ezsp-ncp`](efr32mg12/README.md#ezsp-ncp) | EZSP NCP (UART, RTS/CTS) for ZHA / Zigbee2MQTT |
| EFR32MG12 | [`efr32mg12/ot-rcp`](efr32mg12/README.md#ot-rcp) | OpenThread RCP (Spinel, UART, RTS/CTS) for the OpenThread Border Router add-on |
| EFR32MG12 | [`efr32mg12/ezsp-ncp`](efr32mg12/README.md) | EZSP NCP (UART, RTS/CTS) for ZHA / Zigbee2MQTT |
| EFR32MG12 | [`efr32mg12/nvm-reader`](efr32mg12/README.md#nvm-reader) | Temporary image that reads out the NVM3 area, for `cube_radio.py nvm-backup` |
| EFR32BG22 | [`efr32bg22/hci-rcp`](efr32bg22/hci-rcp) | Bluetooth HCI RCP (H4, 115200, no flow control) for BlueZ: `btattach -B /dev/ttyS0 -P h4 -S 115200 -N`. Has the UART-break escape hatch; the controller also enters the bootloader on vendor command `0xFC18`. |
| ZGM130S | | Not yet. A Z-Wave controller and a wM-Bus receiver are planned. |

## Building

```bash
tools/radio/firmware/build.sh efr32mg12/ezsp-ncp
```

`build.sh CHIP/PROJECT` builds the `cube-radio-firmware:gsdk-4.4.6` image
from the [`Dockerfile`](Dockerfile), then runs
[`build-in-container.sh`](build-in-container.sh) for that project, as your
user. The first run downloads about 1.5 GB, all pinned by SHA-256:
- Gecko SDK 4.4.6;
- GCC 12.2;
- slc-cli 6.0.22, with its Java and Python packs.

After that a build takes about 2 minutes.

If Docker listens on a non-default socket, set `DOCKER_HOST` first, for
example `DOCKER_HOST=unix:///mnt/wsl/shared-docker/docker.sock`.

Output goes to `tools/radio/firmware/out/CHIP/PROJECT/`, which is gitignored:

| File | What it is |
|---|---|
| `NAME.gbl` | The image to flash. If the firmware uses NVM3, this GBL also erases the NVM3 area. |
| `NAME-keep-nvm3.gbl` | Only for firmware that uses NVM3. It leaves NVM3 alone, to upgrade the same firmware and keep its data. |
| `NAME.out`, `NAME.map` | ELF and linker map, for checking the build |
| `NAME.bin` | Flat image from the link address, which the GBL wraps |

## How a build works

1. `build.conf` is sourced from the project folder. It sets:
   - `NAME`: the `.slcp` file and output basename;
   - `PART`: the exact part number;
   - `GBL_ARGS`: link address, end of flash and RAM range, for `gbl.py create`.

   It also defines `configure()`.
2. The project folder is copied to a work folder, together with the files in
   the chip's `common/` folder, if there is one. Code every firmware for a
   chip needs, such as the EFR32MG12's escape hatch, lives there; a project
   lists it in its `.slcp` as if it were its own.
3. `slc generate` creates a makefile project for `PART` from `NAME.slcp`.
   slc 6 needs the Python adapter pack passed with `--tool-path`, or every
   template generator fails.
4. `build_id.h` is written into the generated project. It defines
   `BUILD_ID`, the repo's `git describe --always --dirty` passed in from
   `build.sh`, and `BUILD_PART`. Sources can include it.

   `configure()` runs in the generated project. A project generated without
   a board gets its pin blocks commented out behind a `#warning`, and
   `configure()` fills them in with `set_pins FILE TAG NAME=VALUE...`
   ([`set_pins.py`](set_pins.py)). The build stops if any
   `#warning ... not configured` remains.
5. `make` builds the release configuration.
6. [`gbl.py create`](gbl.py) writes the GBL. We use our own writer because
   `silabs.com` refuses scripted downloads, so Simplicity Commander can't be
   pinned in the Dockerfile. It uses only the four original
   tags: `HEADER_V3`, `APPLICATION`, `PROG` and `END`. Every Gecko
   bootloader understands those. Before writing, it checks the image the way
   a bootloader's `verifyApplication` will: SP in RAM, reset vector inside
   the image, and application properties present and unsigned.
7. If the ELF defines `linker_nvm_begin` and `linker_nvm_end`, `NAME.gbl` gets
   `--erase` over that range. The image is preceded by a `PROG` tag of `0xFF`
   bytes, which the bootloader writes by erasing each page first.

   Another firmware's NVM3 data survives a normal GBL flash, because only the
   pages a GBL writes get erased. It can stop the new firmware at boot: on
   the EFR32MG12, stock data overflowed the NCP's NVM3 cache, and the token
   manager asserted on every boot.

## Inspecting a GBL

[`gbl.py`](gbl.py) handles GBL files in both directions:
- `create` is what the build uses (above).
- `info` lists every tag with its offset and length, then decodes the header,
  the application tag and the address range of each program chunk. It also
  checks the CRC. It reads any GBL, including compressed, encrypted and
  signed ones, such as a stock image found on the hub. It names their tags
  without decoding the contents.
- `hex` converts one for an SWD probe; see below.

```bash
python3 tools/radio/firmware/gbl.py info tools/radio/firmware/out/efr32mg12/ezsp-ncp/cube-ezsp-ncp.gbl
```

## Recovering over SWD

[`gbl.py hex`](gbl.py) turns an unencrypted GBL into Intel HEX
holding exactly the bytes its `PROG` and `ERASEPROG` tags would write. An SWD
probe can then put a known image back when the bootloader can't be reached.
[`swd_halt_after_reset.py`](swd_halt_after_reset.py) halts an EFR32 Series 1
core right after reset, using pyOCD and a CMSIS-DAP probe. It is for firmware
that resets in a loop and drops the debug connection, where OpenOCD's
connect-under-reset can't finish.
For the EFR32MG12, see
[`docs/ai/mg12-swd-recovery.md`](../../../docs/ai/mg12-swd-recovery.md).

## Adding a project

Create `CHIP/PROJECT/` containing:
- a `NAME.slcp`;
- its sources;
- a `build.conf` modelled on
  [`efr32mg12/ezsp-ncp/build.conf`](efr32mg12/ezsp-ncp/build.conf).

A project that doesn't use the SDK's generator sets `BUILD_SYSTEM=make` in its
`build.conf` and has a `Makefile` instead of a `.slcp`; see
[`efr32mg12/nvm-reader`](efr32mg12/nvm-reader). Sources that several projects for
one chip share go in `CHIP/common/`, which is copied into each build.

Put board facts that apply to every firmware for that chip in
`CHIP/README.md`.

Gecko SDK 4.4 covers the EFR32MG12 (Series 1) and the EFR32BG22 (Series 2).
Whether it still builds for the ZGM130S (Z-Wave 700 series) is not checked
yet.
