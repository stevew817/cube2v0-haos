# Recovering the EFR32MG12 over SWD

Use this when the MG12's application cannot be talked into the bootloader:
- it doesn't answer the Futurehome ping;
- it doesn't answer EZSP;
- the PA4 escape hatch fails.

This happened with the first EZSP NCP image (see
[Leftover NVM3 data](updating-to-zigbee-EZSP-NCP.md#leftover-nvm3-data)).
Debug access on this chip is not locked, so SWD always works.

The order matters:
1. Back up.
2. Find out where the firmware hangs.
3. Write stock 1.15.3 back.

The first NCP image was recovered this way; see [What was done to recover it](#what-was-done-to-recover-it).

## Wiring

| Probe | Module pin | Notes |
|---|---|---|
| SWCLK | PF0 | |
| SWDIO | PF1 | |
| GND | GND | |
| VTref | Module supply | Only for level sensing. Do not power the module from the probe; the hub powers it. |
| nRESET | nRESET | Needed when the firmware resets in a loop, which is how the first NCP failed. The hub's GPIO1_A0 is on the same line, and the hub leaves it as an input when idle. |
| SWO | PF2 | Optional; not needed here. |

Keep the hub powered and booted, with the `efr32mg12-power-on` overlay
applied. Stop anything that has the CP2102N port open.

The probe used was a Sipeed RV CMSIS-DAP (`d6e7:3507`, CMSIS-DAP v2), attached
to WSL with `usbipd`. Any CMSIS-DAP probe or a J-Link should do. The tools ran
like this:
- **pyOCD:** in WSL, with `pip install pyocd`, using its generic `cortex_m`
  target. That target needs no Silicon Labs pack for halting and reading
  memory, but pyOCD has no flash algorithm for this part.
- **OpenOCD 0.12:** for flashing, from Debian's package in a container, so
  nothing needed installing in WSL:

```bash
printf 'FROM debian:trixie-slim\nRUN apt-get update && apt-get install -y --no-install-recommends openocd\n' | docker build -t cube-openocd -
docker run --rm --privileged -v /dev/bus/usb:/dev/bus/usb -v "$PWD:/w" -w /w cube-openocd \
  openocd -f interface/cmsis-dap.cfg -c "transport select swd" -c "adapter speed 1000" -f target/efm32.cfg -c init ...
```

## 1. Connect

A healthy chip connects directly. OpenOCD with `target/efm32.cfg` and no
`reset_config` should report a Cortex-M4 and a 1024 KiB, 2 KiB-page flash
bank. It names the part "EFR32MG2P", which is a quirk of its driver.

**Firmware that resets in a loop** drops the debug port before any tool can
use it: the `DPIDR` read itself fails. OpenOCD's
`reset_config srst_only srst_nogate connect_assert_srst` does not help here.
With nRESET held, `DPIDR` reads, but the system power domain never acknowledges
`CSYSPWRUPREQ`, so `dap init` times out. pyOCD's connect-under-reset gets
`WAIT` on every AP access for the same reason.

What works is [`tools/radio/firmware/swd_halt_after_reset.py`](../../tools/radio/firmware/swd_halt_after_reset.py). It:
1. holds nRESET;
2. powers up the debug port;
3. releases nRESET;
4. waits for the power-up ack;
5. writes `DHCSR` to halt the core.

The bootloader stages leave enough time for the halt to land before the
application starts.

```bash
python3 tools/radio/firmware/swd_halt_after_reset.py
```

It should print `core halted ... DHCSR 0x03030003`. Every command below then
attaches without a reset, and leaves the core halted when it disconnects:

```bash
pyocd commander -t cortex_m -O connect_mode=attach -O resume_on_disconnect=false -c "status" -c "reg pc"
```

OpenOCD also connects normally to the halted core.

## 2. Back up before changing anything

With the core halted (pyOCD `commander`, as above):

```
savemem 0x0 0x100000 mg12-main-flash.bin
savemem 0x0FE00000 0x800 mg12-userdata.bin
savemem 0x0FE04000 0x800 mg12-lockbits.bin
savemem 0x0FE10000 0x9800 mg12-bootloader.bin
```

In OpenOCD, the same reads are `dump_image FILE ADDRESS LENGTH`.

The last three regions were read earlier through a patched stock image
([original-radio-fw.md](original-radio-fw.md#the-bootloader-and-the-chip)),
so they can be compared. They should not have changed:

| Region | SHA-256 of the earlier dump |
|---|---|
| User data | `e403dccaa302de689940b8f5d851d1ffc3753b6e99c58d8f7c01ba0c22d0f310` |
| Lock bits | `d0ff1b294b5288d1ae1421eadf5b2d38a8752b76d472ff30bed9028e25b1c5b8` |
| Bootloader | `527d65ce0d29bc84d905c400c1287e17d767b55302ffcc3e76b2b0fe9fb4499e` |

The main flash dump holds:
- the NCP image, from `0x0` to `0x38830`;
- whatever is left of the stock image beyond that;
- NVM3, from `0xF7000` to `0x100000`.

Keep the dump in `backup-oem/` (gitignored), not in a build output folder. It is the only copy of whatever Zigbee network data survives.

## 3. Find where it stops

```
reset run
sleep 2000
halt
reg pc
reg lr
reg sp
mdw 0xE000ED28
mdw 0xE000ED2C
mdw 0xE000ED34
mdw 0xE000ED38
mdw 0x400E5004
mdw 0x20000000 2
resume
sleep 500
halt
reg pc
resume
sleep 500
halt
reg pc
```

The reads are, in order:

| Address | Register | What it shows |
|---|---|---|
| `0xE000ED28` | CFSR | Which fault, if any |
| `0xE000ED2C` | HFSR | Whether a hard fault was escalated |
| `0xE000ED34` | MMFAR | Faulting address for a memory-management fault |
| `0xE000ED38` | BFAR | Faulting address for a bus fault |
| `0x400E5004` | `RMU_RSTCAUSE` | Why the chip last reset |
| `0x20000000` | Gecko reset-cause words | What the bootloader will see on the next reset |

If the PC stays in one small range, the firmware hangs. If the PC keeps
landing in start-up code, or `RSTCAUSE` shows system or watchdog resets, it
resets in a loop.

To map a PC or LR to a function, use the ELF of the image that is on the
chip. Keep a copy of that build's output before rebuilding, for example in
`tools/radio/firmware/out/efr32mg12/ezsp-ncp-on-hub-<date>/`, which is
gitignored.

```bash
cd tools/radio/firmware
docker run --rm -v "$PWD/out:/o:ro" cube-radio-firmware:gsdk-4.4.6 \
  arm-none-eabi-addr2line -f -e /o/efr32mg12/ezsp-ncp-on-hub-<date>/cube-ezsp-ncp.out 0xPC 0xLR
```

## 4. Write stock 1.15.3 back

Make the HEX file from the stock GBL. Don't commit it: it is Futurehome's
firmware.

```bash
python3 tools/radio/firmware/gbl.py hex gecko_ncp.gbl tools/radio/firmware/out/efr32mg12/stock-1.15.3/gecko_ncp-1.15.3.hex
```

The stock GBL is `/var/lib/futurehome/zigbee-ad/firmware/gecko_ncp.gbl` on the
stock rootfs, with SHA-256 `a2c51db8…4abee284`. The HEX holds two chunks:
- `0x0`–`0xAC`, the vector table;
- `0x200`–`0x4F2C0`.

Write it:

```
halt
flash write_image erase gecko_ncp-1.15.3.hex
verify_image gecko_ncp-1.15.3.hex
reset run
```

`erase` erases only the 2 KB pages the image touches, `0x0` to `0x4F800`. That
covers all of the NCP's code, and leaves the top of flash alone. Then, on the
hub:

```bash
cube_radio.py detect --radio efr32mg12
```

It should report version 1.15.3.

If stock 1.15.3 comes up but misbehaves, the cause may be the NVM3 data the NCP
left at `0xF7000`. In that case erase that area and reset:

```
halt
flash erase_address 0xF7000 0x9000
reset run
```

## Don't

- **Don't use `efm32 debuglock`.** It locks debug access.
- **Don't run a device erase or unlock through the AAP.**
- **Don't write anything from `0x0FE00000` to `0x0FE1A000`.** That range holds
  the user data page (manufacturing tokens such as CTUNE), the lock bits, and the
  Futurehome bootloader.

Writing main flash, `0x0` to `0x100000`, is all recovery needs.

## What was done to recover it

1. **Halted.** `swd_halt_after_reset.py` stopped the first NCP in `memset`,
   called from `_start`.
2. **Backed up.** All four regions were read. User data, lock bits and
   bootloader matched the earlier hashes. The NVM3 area was also saved on its
   own as `mg12-nvm3-0xF7000.bin`, 36864 bytes, SHA-256 `0328730f…818292ed`. A
   second read through SWD matched it.

   This NVM3 copy was taken after the NCP had booted many times. Before each
   assert, `sl_token_init` may have written default tokens into it, so it may
   not be byte-identical to what the stock firmware last left there.
3. **Found the fault.** Vector catch on every fault and on core reset
   (`DEMCR = 0x010007F1`) stopped the NCP in a UsageFault. The saved PC was
   `halInternalAssertFault`, for `sl_token_manager.c:278`, which is the NVM3
   cache overflow assert. Details are in the
   [Leftover NVM3 data](updating-to-zigbee-EZSP-NCP.md#leftover-nvm3-data).
4. **Wrote stock back.** OpenOCD ran `flash write_image erase` with
   `gecko_ncp-1.15.3.hex`, followed by `verify_image`, which matched all
   323948 bytes. The gap from `0xAC` to `0x200` reads `FF`, and NVM3 was
   unchanged by the write.
5. **Checked it runs.** With vector catch still on, `reset halt` stopped in the
   bootloader at `0x0FE10000`. After 3 s of running, the core was in stock
   code with `CFSR` 0.
6. **Released.** `DEMCR` was cleared so that no vector catch survives, and the
   chip was reset. It ran stock 1.15.3 again.

   Always clear `DEMCR` before leaving. A vector catch left set halts the core
   at every reset until the next power-on.

The backups are in `backup-oem/mg12-swd-<date>/`, with a `SHA256SUMS`
file. Like the rest of `backup-oem/`, that folder is gitignored. The files hold
Futurehome's firmware and network data.

