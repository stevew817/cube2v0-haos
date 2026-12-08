# Radio firmware tools

`cube_radio.py` identifies which firmware each of the Cube's three radio chips
is running, and can flash a new image onto the EFR32MG12 and the EFR32BG22
through their stock bootloaders. Flashing the ZGM130S comes later.

| Chip | Port | Firmware it can identify |
|------|------|--------------------------|
| EFR32BG22 | `/dev/ttyS0` | BGAPI Bluetooth NCP (stock), its BGAPI UART DFU bootloader, HCI controller (BlueZ RCP), Gecko bootloader |
| EFR32MG12 | CP2102N, `/dev/serial/by-id/*CP210*` | Futurehome Zigbee coordinator (stock) and its bootloader, EZSP NCP (ZHA / Zigbee2MQTT), OpenThread RCP (Spinel), Gecko bootloader |
| ZGM130S | `/dev/ttyS1` | Z-Wave Serial API (stock), Gecko bootloader. wM-Bus is a placeholder until that firmware exists. |

The protocols for the stock firmware are in
[`docs/ai/original-radio-fw.md`](../../docs/ai/original-radio-fw.md).

## Running it

The script uses only the Python standard library. The HAOS host has no Python,
so run it in a throwaway privileged container. The supervisor image is already
on the hub and has Python. Privileged access gives the container the serial
devices and a writable `/sys/class/gpio` for the reset retry described below.
From a host shell on the hub:

```bash
mkdir -p /mnt/data/cube-radio
# copy tools/radio/cube_radio.py there, e.g. with scp, then:
docker run --rm --privileged -v /dev:/dev -v /mnt/data/cube-radio:/w:ro \
  --entrypoint python3 ghcr.io/home-assistant/aarch64-hassio-supervisor:latest \
  /w/cube_radio.py detect
```

Don't add `-I` (isolated mode) to the Python command line. It is harmless for
`detect`, but it drops `/w` from the import path, so other scripts in `/w`
can't import `cube_radio`.

Stop anything that has a radio's port open first (ZHA, Zigbee2MQTT, Z-Wave JS,
the Bluetooth integration). The script lists the processes it can see holding
a port and skips that chip; `--force` probes it anyway. It cannot see
processes in other containers.

A chip whose `*-power-on` overlay is not applied is reported as `power: off`
and skipped. See [Radio DT overlays](../../docs/hardware.md#radio-dt-overlays).

## Options

| Option | Effect |
|--------|--------|
| `--radio efr32bg22\|efr32mg12\|zgm130s` | Only probe that chip. Repeatable. |
| `--port CHIP=PATH` | Use another serial port for that chip. |
| `--no-reset` | Never reset a chip. The stock BGAPI 2.13 firmware reports its version only in the boot event, so without a reset the BG22 shows no version. A silent chip is also not reset and probed again. |
| `--json` | Print the results as JSON. |
| `-v` | Hex dump every byte sent and received to stderr. |

The exit status is 0 when every probed chip was identified.

## Flashing the EFR32MG12

```bash
docker run --rm --privileged -v /dev:/dev -v /mnt/data/cube-radio:/w:ro \
  --entrypoint python3 ghcr.io/home-assistant/aarch64-hassio-supervisor:latest \
  -u /w/cube_radio.py flash efr32mg12 /w/IMAGE.gbl
```

This uses the stock Futurehome DFU path, which is described in
[`docs/ai/original-radio-fw.md`](../../docs/ai/original-radio-fw.md):

1. The chip enters the bootloader (see below).
2. Command 0x0007 starts DFU.
3. The GBL goes over XMODEM-CRC.
4. Event 0x0008 reports the result.
5. Command 0x0009 starts the application.

The command works as follows:

- It checks the GBL's structure and end-tag CRC before touching the chip.
- It shows what the chip runs now, and prints a warning.
- It asks you to type `yes`. `--yes` skips the question, and is required when
  stdin isn't a terminal.
- It probes the chip again afterwards.
- If the chip is already in the Futurehome bootloader, for example after an
  interrupted run, it picks up from there.
- If the bootloader rejects the image, the chip stays in the bootloader and the
  command exits with status 1. Run it again with a good image.

A full image takes about a minute. The stock 1.15.3 image
(`/var/lib/futurehome/zigbee-ad/firmware/gecko_ncp.gbl` on the stock rootfs)
re-flashed this way.

A stock image with its version byte changed to 1.15.99 also flashed, and the
chip then reported 1.15.99. So the bootloader rewrites flash and accepts
unsigned images that Futurehome didn't build.

The command gets into the bootloader the first way that works:

1. **Stock Futurehome application.** It answers ping with `0x04`. Command
   0x0006 sends it into the bootloader.
2. **EZSP NCP.** It answers an ASH reset. The command does the version
   handshake, then sends `launchStandaloneBootloader` (`0x008F`) with mode 1.
   Gecko SDK 4.4 ignores mode 0.
3. **OpenThread RCP.** It answers a Spinel property read at 460800 or 115200
   baud. The command sends Spinel `RESET` with type `BOOTLOADER` (3) at that
   speed, then goes back to 115200 for the bootloader. An RCP built without
   bootloader support just restarts, and the escape hatch takes over.
4. **PA4 escape hatch.** Used when nothing else gets the chip there. The command drives
   GPIO1_A3 low, which is wired to the module's PA4, pulses nRESET, and keeps
   GPIO1_A3 low for 2 s. Firmware built in
   [`firmware/efr32mg12`](firmware/efr32mg12/README.md) reboots into the
   bootloader if PA4 reads low for 50 ms at start-up. Other firmware just
   restarts, and the stock application is then sent in with 0x0006. This
   drives host GPIOs, so it only works in a privileged container.

Firmware outside these four may leave the chip reachable only over SWD.

| Option | Effect |
|--------|--------|
| `--port PATH` | Use another serial port. |
| `--yes` | Don't ask for confirmation. |
| `--only-stock` | Flash only a chip that runs its stock firmware or waits in the stock bootloader. Any other firmware is left alone, with exit status 0. A chip that can't be identified, even after a reset, isn't flashed, with exit status 1. |
| `--nvm3 BACKUP` | Also write an NVM3 backup; see [NVM backups](#nvm-backups). |
| `--force` | Flash even if the chip looks powered off or the port is in use. |
| `-v` | Hex dump the traffic to stderr. The XMODEM blocks aren't dumped. |

## NVM backups

`nvm-backup` saves a radio's stored network to a file. Mount the folder it
writes to without `:ro`:

```bash
docker run --rm --privileged -v /dev:/dev -v /mnt/data/cube-radio:/w \
  --entrypoint python3 ghcr.io/home-assistant/aarch64-hassio-supervisor:latest \
  -u /w/cube_radio.py nvm-backup zgm130s /w/zgm130s-nvm.bin
```

Both chips are read twice, and the file is only written if the reads match. An
existing file is never overwritten. The files hold network keys.

- **`zgm130s`** reads the 48 KB NVM through the stock Serial API. It changes
  nothing on the chip and takes about 2 minutes. `cube_radio.py` can't write it
  back.
- **`efr32mg12 OUT --reader cube-nvm-reader.gbl`** saves the NVM3 area, 36 KB at
  `0xF7000`. No firmware on this chip offers a way to read it, so the command
  **replaces the firmware** with the small
  [`nvm-reader`](firmware/efr32mg12/README.md#nvm-reader), which leaves NVM3
  alone. The reader stays on the chip: flash the firmware you want afterwards.
  `--only-stock` works as it does for `flash`.

To go back to the stock Zigbee firmware with its data:

```bash
docker run --rm --privileged -v /dev:/dev -v /mnt/data/cube-radio:/w:ro \
  --entrypoint python3 ghcr.io/home-assistant/aarch64-hassio-supervisor:latest \
  -u /w/cube_radio.py flash efr32mg12 /w/gecko_ncp.gbl --nvm3 /w/efr32mg12-nvm3.bin
```

`--nvm3` refuses a GBL that writes the NVM3 area itself, such as
`cube-ezsp-ncp.gbl`. Only restore a backup onto the firmware it came from.

What the hub tests covered is in
[`updating-to-zigbee-EZSP-NCP.md`](../../docs/ai/updating-to-zigbee-EZSP-NCP.md#tested-on-the-hub).

## Automatic flash after a full image flash

`cube2v0-eu-radio-firstboot.service` runs `flash CHIP CHIP.gbl --only-stock` on
the first boot after a full flash, before `cube2v0-eu-radios.service` and the
Supervisor start. The EFR32BG22 gets the HCI RCP and the EFR32MG12 the EZSP NCP.
Before that it runs `nvm-backup` for the ZGM130S and the EFR32MG12.

- **Trigger:** the directory `/mnt/overlay/cube2v0-eu/radio-firstboot-pending`.
  The build puts it in the overlay partition image. RAUC bundles don't contain
  that partition, so an OS update never creates it. A device wipe formats the
  partition without it.
- **Backups:** `zgm130s-nvm.bin` and `efr32mg12-nvm3.bin` in
  `/mnt/overlay/cube2v0-eu/radio-backup/`. The EFR32MG12 isn't flashed until its
  backup exists, except on the fifth boot. An existing backup is never replaced.
- **Retries:** the directory is removed once every chip is settled. After a
  failure or power cut it stays, and the next boot tries again, 5 boots in all.
- **Firmware:** `/usr/lib/cube2v0-eu/radio/CHIP.gbl`, next to `cube_radio.py`.
  `build.sh` in the repository root compiles what its `RADIO_FIRMWARE` list
  names. To add a chip, give it a flasher in `cube_radio.py` and add it there.
- **Log:** `journalctl -u cube2v0-eu-radio-firstboot`

## Switching on an installed hub

`/usr/sbin/cube-radio` switches a radio to a firmware shipped in the OS image.
The [Cube Radios app](../../radio-app/README.md) starts the same script through
`cube2v0-eu-radio-switch@REQUEST.service`, where `REQUEST` is `status`,
`set:FIRMWARE`, `update:FIRMWARE` or one of the others listed in the script.

| Command | Effect |
|---|---|
| `cube-radio` | Shows each radio, its firmware and the alternatives |
| `cube-radio set FIRMWARE` | Switches to `zigbee`, `thread` or `bluetooth`. Erases the network stored on the chip. |
| `cube-radio update FIRMWARE` | Writes this image's build of the firmware the chip already runs, and keeps its network. Refuses if the chip runs something else. |
| `cube-radio factory FILE.gbl` | Puts the factory Zigbee firmware back, with the NVM backup from the first boot. `--nvm FILE` takes another backup, `--no-nvm` none. Only takes files listed in `/usr/lib/cube2v0-eu/radio/factory-firmware`. |
| `cube-radio zwave-backup` | Saves the Z-Wave NVM next to the first-boot backups |
| `cube-radio zwave-restore FILE` | Writes a Z-Wave backup back. Use Z-Wave JS if you can: see [Restoring a Z-Wave backup](#restoring-a-z-wave-backup). |

- It refuses while another process has the port open, and names the container.
- Stock Zigbee firmware is backed up first, as on the first boot.
  `--no-backup` skips that.
- **Adding a firmware:** add the image to `RADIO_FIRMWARE` in `build.sh`, under
  `switch/`, and a line to
  `/usr/lib/cube2v0-eu/radio/catalog` in the rootfs overlay.
- **Log:** `journalctl -u 'cube2v0-eu-radio-switch@*'`

### Restoring a Z-Wave backup

**Use Z-Wave JS.** It converts a backup before writing it, so it also takes the
ones `nvm-restore` refuses. `cube_radio.py nvm-restore`, behind
`cube-radio zwave-restore` and the app, is for when Z-Wave JS isn't an option.

The ZGM130S can't be repaired: its bootloader takes only images signed with a key
that isn't public, and there is no factory image to put back.

**The end of the NVM is dangerous to write.** In Gecko SDK 4.4.6's ZGM130S library,
`zpal_nvm_backup_write` erases the page that holds a write's *end* address, unless
the write starts on a page boundary. A write up to the end of the NVM therefore
tries to erase the page after it. Z-Wave JS warns that this page can hold the
bootloader's keys. What the factory 7.11 firmware does isn't known.

`nvm-restore` therefore:

- refuses a backup whose last 4 bytes aren't `0xFF`, with no way to override it,
  and leaves the blank end out when it writes. Many backups are refused: it depends
  on where NVM3 was in its cycle through the pages.
- refuses damaged files, and backups from another Z-Wave version than the chip runs.
- saves the chip's current NVM first.
- reads everything back before it restarts the chip, and makes up to 3 attempts. If
  all fail, it doesn't restart the chip. Keep the hub powered, leave Z-Wave JS
  stopped, and run it again.

A power cut or hub restart during the write can still leave the chip with half an
NVM. Whether the factory firmware starts up from that isn't known.

Tested only against a simulated chip, never on a hub.

## Entering the bootloader without flashing

```bash
docker run --rm --privileged -v /dev:/dev -v /sys:/sys -v /mnt/data/cube-radio:/w:ro \
  --entrypoint python3 ghcr.io/home-assistant/aarch64-hassio-supervisor:latest \
  -u /w/cube_radio.py bootloader efr32mg12 [--via hatch]
```

This takes the same steps as `flash` and then stops, which is useful for
testing each way in. `--via hatch` skips straight to the escape hatch. The chip
stays in the bootloader until `flash` writes an image, or until something sends
it Futurehome command 0x0009.

## EFR32BG22: entering and leaving the DFU bootloader

```bash
docker run --rm --privileged -v /dev:/dev -v /mnt/data/cube-radio:/w:ro \
  --entrypoint python3 ghcr.io/home-assistant/aarch64-hassio-supervisor:latest \
  -u /w/cube_radio.py bootloader efr32bg22
# ... and back:
docker run --rm --privileged -v /dev:/dev -v /mnt/data/cube-radio:/w:ro \
  --entrypoint python3 ghcr.io/home-assistant/aarch64-hassio-supervisor:latest \
  -u /w/cube_radio.py run efr32bg22
```

`bootloader` gets into the BGAPI UART DFU bootloader:
- from the stock BGAPI NCP, with `system_reset(1)`;
- from a Silicon Labs HCI RCP, with the vendor command `0xFC18`.

`run` sends `dfu_reset(0)`. It fails, leaving the chip in DFU, when the bootloader refuses to start the application. `detect` reports a chip waiting in DFU as `bgapi-dfu`.

`bg22_probe.py` runs the two BG22 experiments that write nothing to flash: a UART break held across nRESET, and a GBL upload without PROG tags. Copy it next to `cube_radio.py` and run it the same way.

`bootloader efr32bg22 --via hatch` holds a UART break (the module's PA06 low) across an nRESET pulse. Only firmware built in `firmware/efr32bg22` honours it; with `--via auto` it is the last resort.

On an image with `cube2v0-eu-radios.service`, an HCI RCP on the BG22 is attached to BlueZ at boot, and `btattach` holds `/dev/ttyS0`. Before `bootloader` or `flash`, run `systemctl stop cube2v0-eu-hci-uart@ttyS0` on the host. Afterwards, run `systemctl restart cube2v0-eu-radios` ([hardware.md](../../docs/hardware.md#radio-services-at-boot)).

### Flashing the EFR32BG22

```bash
docker run --rm --privileged -v /dev:/dev -v /mnt/data/cube-radio:/w:ro \
  --entrypoint python3 ghcr.io/home-assistant/aarch64-hassio-supervisor:latest \
  -u /w/cube_radio.py flash efr32bg22 /w/cube-hci-rcp.gbl
```

`flash` only takes GBLs made with `gbl.py create --vector-last`: until the last 4-byte tag lands, the reset vector is erased and the chip stays in DFU. The first flash destroys the stock BGAPI NCP for good.

See [`docs/ai/updating-to-bluetooth-HCI.md`](../../docs/ai/updating-to-bluetooth-HCI.md).

## How a chip is probed

Each chip is tried with one protocol at a time, in the order in the table above,
and probing stops at the first that answers. The firmware that is most likely
present is asked first. Requests for one protocol are garbage to firmware that
speaks another, so a later probe can meet firmware that is confused by an earlier
one. If a result looks wrong, power-cycle the chip and probe again with `-v`.

If no protocol answers, the script pulses the chip's nRESET line with the port
open, waits for the boot messages to drain, and runs the probes once more. The
result is then marked "answered only after an nRESET pulse". On one hub the
stock EFR32MG12 firmware was silent hours after power-on and answered normally
after a reset. On the same model, our Thread RCP was silent after a hub restart,
also until a reset. The cause isn't known, so `cube2v0-eu-radios` resets a silent
EFR32MG12 at boot too. `--no-reset` disables this here.

The last probe sends a newline, which makes a Gecko bootloader reprint its menu.
That identifies a chip with no valid application.

## Building firmware

Replacement firmware is built from source in [`firmware/`](firmware/README.md).

## Tests

```bash
python3 tools/radio/test_cube_radio.py
python3 tools/radio/test_cube_radio_switch.py   # cube-radio; needs busybox and jq
```

The tests run offline. They check the framing against bytes captured from the
stock firmware and against the ASH examples in Silicon Labs UG101. Then they run
the whole detect path against simulated radios on a pty. The flash tests run
against a simulated Futurehome bootloader, which checks every XMODEM block and
reassembles the image. In front of that bootloader they put either the stock
application, an EZSP NCP or an OpenThread RCP. The simulated NCP launches the
bootloader only for a nonzero mode. The simulated RCP only hears frames sent at
460800 baud, read from the pty's settings. Both read the simulated PA4 shortly
after a simulated nRESET for the escape hatch.
