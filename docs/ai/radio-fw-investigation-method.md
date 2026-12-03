# How a radio's stock firmware and DFU path were investigated

This is the method that worked for the EFR32MG12 (Zigbee). It took the chip from "unknown Futurehome firmware" to "switchable between stock and our own EZSP NCP without SWD". The same steps apply to the EFR32BG22 and the ZGM130S.

The facts found are in:
- [original-radio-fw.md](original-radio-fw.md): stock firmware and hardware only.
- [updating-to-zigbee-EZSP-NCP.md](updating-to-zigbee-EZSP-NCP.md): switching between stock and the replacement firmware.
- [mg12-swd-recovery.md](mg12-swd-recovery.md): the one time SWD was needed.

## Ground rules

These held throughout and should hold for the other chips.

- **Don't brick.** Before any upload, know two things: how the new image gets back into the bootloader, and what recovers the chip if that fails. SWD is the last resort, not part of a plan. The pads are tiny and need the hub opened and soldered. Know whether debug access is locked before relying on it.
- **Change one thing at a time.** Use the least risky image that answers the question: first the identical stock image, then stock with one byte changed, then stock with a small patch, and only then our own build.
- **Keep the stock path intact.** Every patched stock image kept the stock bootloader-entry command untouched, so stock could always be flashed back the normal way.
- **Keep OEM material private.** Dumps go to `backup-oem/<what>-<date>/` with a `SHA256SUMS` file. That folder is gitignored, and so is the stock rootfs backup `backup-oem/rootfs.img`. Futurehome binaries, dumps and network data stay out of the repo and out of published pages. Never paste Silicon Labs MSLA sample files into the repo either.
- **Keep the docs separate.** Stock facts go in `original-radio-fw.md`. Plans and results for a replacement firmware go in `docs/ai/updating-to-<target>.md`, linked from `docs/README.md`.
- **Never use the destructive debug operations.** No `efm32 debuglock`, no AAP device erase, and no writes to the bootloader or information pages.

## Working on the hub

The hub runs this repo's HAOS build. SSH lands in the HAOS host shell, as root on port 22223. Ask the user for the password, and don't store it anywhere. Port 22223 doesn't survive a reboot, so never reboot the hub.

The host has no Python. Run tools in a throwaway privileged container from the supervisor image:

```bash
docker run --rm -i --privileged -v /dev:/dev -v /mnt/data/cube-radio:/w \
  --entrypoint python3 ghcr.io/home-assistant/aarch64-hassio-supervisor:latest /w/<script>.py
```

Copy files to `/mnt/data/cube-radio/` with ssh and stdin redirection, then compare SHA-256 on both ends. A helper that redirects stdin from `/dev/null` silently uploads empty files.

The Home Assistant image (`ghcr.io/home-assistant/qemuarm-64-homeassistant:<version>`) carries bellows, zigpy and zwave-js-server's Python deps. Use it as a throwaway container to test against the real host libraries.

Only stop or kill containers you started. Never touch `hassio_supervisor`.

The radios' nRESET and other control lines are SoC GPIOs. They are driven through sysfs from inside the privileged container: `cube_radio.py` `pulse_reset` and `gpio_held_low`. The lines are listed in `RADIOS` in `tools/radio/cube_radio.py` and in [hardware.md](../hardware.md).

## Steps

### 1. Identify what runs, passively

Probe the UART with every candidate protocol and record what answers:
- the vendor protocol;
- EZSP/ASH;
- Spinel;
- HCI/H5;
- BGAPI;
- the Z-Wave Serial API;
- the Gecko bootloader menu.

If nothing answers, retry once after an nRESET pulse. `cube_radio.py detect` does this. Record:
- version strings and version structs;
- the stock bootloader's version, if the app reports it (BGAPI's boot event does);
- capability bitmaps, such as the Z-Wave Serial API's function list.

### 2. Mine the stock software

The stock rootfs backup is `backup-oem/rootfs.img`, an ext4 image. Read it without mounting, using `/sbin/debugfs -R "ls -p <dir>"` and `dump`.

Look for three things:
- **The host program that talks to the chip.** For Zigbee this was `zigbee-ad`, a static ARMv7 binary. Its strings and symbol names gave:
  - the frame format;
  - the command table (signature to name);
  - the whole DFU sequence (`StartBootloader`, `dfuStartReq`, `uploadXmodem`, `waitDfuResult`, `mainStartReq`).
- **The firmware images it ships,** usually a `.gbl` with a version file next to it. Parse the GBL tags: header, application, PROG/ERASEPROG chunks, signature and encryption. Note the link address, `ApplicationProperties_t` (`signatureType`, product ID) and the SDK or stack version strings.
- **Helper tools and udev rules,** such as `fh-gpio-set zigbee-rst`, `zw_programmer` and `fh-zw-flash`. They tell you which GPIO does what and whether the stock system ever used the chip.

### 3. Read the stock application

Disassemble the shipped image with `arm-none-eabi-objdump` from the build image `cube-radio-firmware:gsdk-4.4.6`. Find out:
- **How it enters the bootloader.** For the MG12, the `update-fw` handler drains the UART, then writes `0xF00F0202` to `0x20000000` and resets. That is Gecko's `bootloader_rebootAndInstall()`, so any firmware that does the same reaches the bootloader.
- **Which GPIOs it touches.** This shows the UART pins, flow control, any front-end module, and pins nobody uses.
- **A rarely used command handler that can be patched.** For the MG12 these were `time` and `tx-power`.

### 4. Prove the DFU path with stock images

1. **Same image.** Flash the identical stock image. This proves entry, transfer, result and exit, and the chip ends where it started.
2. **One byte changed.** Change one byte, for example the patch number in the version reply, and recompute the GBL end CRC. If the chip then reports the changed version, the bootloader really rewrites flash, accepts images Futurehome didn't build, and checks no signature or CRC.
3. **Restore.** Flash stock back.

Build the flasher into `cube_radio.py` with offline tests against a fake radio (`test_cube_radio.py`) before it touches the hub.

### 5. Read the bootloader and the chip through a patched stock image

Patch the spare handler into a memory read, for example 64 bytes from a 4-byte address. Keep the stock bootloader-entry command untouched. Flash it, then read:

| Region (Series 1 addresses; Series 2 differs) | What it settles |
|---|---|
| Bootloader (`0x0FE10000` on Series 1) | Gecko bootloader version, capabilities word, the conditions for staying in the bootloader at reset, `verifyApplication` rules, which GBL tags the parser knows, whether any pin forces entry |
| Device information page | Exact part number, flash and RAM size |
| Lock bits page | Whether SWD debug access is locked |
| User data page | Manufacturing tokens such as CTUNE |

Then flash stock back. Disassembling the bootloader dump settles what our own GBLs must look like. On the MG12 that meant only the `HEADER_V3`, `APPLICATION`, `PROG` and `END` tags, unsigned, with no compression or version dependency. It also showed that a malformed or erased application keeps the chip in the bootloader.

### 6. Map the wiring with a patched stock image

A second patch turned another handler into a 32-bit write limited to peripheral space. With the read and the write, every module pin was:
1. read with pull-up and with pull-down;
2. read while the host toggled each of its outputs (RTS, DTR, spare SoC GPIOs);
3. driven 0/1/0 at low drive strength while the host read its inputs.

This found the flow-control lines and the PA4–GPIO1_A3 link. The escape hatch, the path back into the bootloader independent of the firmware's own protocol, now uses that link.

### 7. Plan the replacement with the exits in place

Before flashing anything that isn't stock:
- **Check the bootloader interface across SDK versions.** The new SDK must still talk to the old bootloader: the reset-cause word, the `ApplicationProperties_t` major version, and the GBL tags it writes.

  For the MG12, comparing Gecko SDK 4.0 and 4.4 against the stock 6.9.2 binary found no break. The catch was in the SDK's own bootloader request: EZSP `launchStandaloneBootloader` checks for the bootloader's COMMUNICATION capability, and in 4.4 it ignores mode 0.
- **Give the escape hatch a pin of its own.** Two earlier designs were dropped:
  - a magic string on the UART, which would swallow the host's first protocol bytes;
  - counting RTS edges, which gave the CTS pin a second job and depended on how fast the host can toggle RTS over USB.

  A spare pin wired to a SoC GPIO, PA4 here, has neither problem.
- **Two ways back into the bootloader.** One through the firmware's own protocol (EZSP `launchStandaloneBootloader`), and one that needs no working firmware: a pin read first thing in `main()`, before any SDK initialisation.
- **The flasher handles every source state.** `cube_radio.py` enters the bootloader from stock, from our firmware, and through the pin.
- **Clear leftover NVM3.** Another firmware's NVM3 data survives a GBL flash, because the bootloader only erases pages the GBL writes. It made the first NCP image assert at boot in a loop. Our GBLs now erase the NVM3 area with a leading `PROG` tag of `0xFF` bytes.

## What went wrong, so it isn't repeated

- **The first NCP image checked the escape-hatch pin after `sl_system_init()`.** Init asserted on stock NVM3 data in a reset loop, so the hatch never ran, and only SWD recovered the chip. Check the pin first thing in `main()`, and prove the hatch on hardware early.
- **A reset-looping chip can't be attached the normal way.** OpenOCD's connect-under-reset could not finish. What worked: hold nRESET, power up the debug port, release nRESET, and halt at once (`tools/radio/firmware/swd_halt_after_reset.py`).
- **Runtime EZSP configuration doesn't resize tables in EmberZNet 7.x.** The sizes are fixed at build time.
