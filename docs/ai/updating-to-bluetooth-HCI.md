# Switching the EFR32BG22 to an HCI RCP for BlueZ

Status: **investigation only.** Nothing has been written to the chip's flash. On a hub:
- DFU entry and exit worked with the new `cube_radio.py` commands;
- the bootloader accepted an unsigned, unencrypted GBL and rejected a bad CRC;
- the stock application stayed in place throughout.

This page records what was found, the plan, and the decision still open.

The goal is to replace the BG22's stock BGAPI NCP with Silicon Labs' Bluetooth RCP, which speaks standard HCI over UART. That lets the HAOS host's BlueZ use the chip, and Home Assistant's Bluetooth integration through it. The switch must never brick the chip.

Related docs:
- [original-radio-fw.md](original-radio-fw.md#ble): the stock firmware, the wiring, and what the stock rootfs has for this chip.
- [radio-fw-investigation-method.md](radio-fw-investigation-method.md): the method and the ground rules.
- [updating-to-zigbee-EZSP-NCP.md](updating-to-zigbee-EZSP-NCP.md): the same work for the EFR32MG12.

## How this differs from the EFR32MG12

| | EFR32MG12 | EFR32BG22 |
|---|---|---|
| Stock image to flash back | `gecko_ncp.gbl` on the stock rootfs | **None.** Futurehome never shipped or used one. |
| Reading the bootloader | Through a patched stock image | Not possible: there is no image to patch, and neither the app nor the bootloader can read memory |
| Spare pin to the SoC | PA4 ↔ GPIO1_A3 | **None known.** Only UART0 TX/RX, nRESET and the supply enable. |
| Bootloader location | Own region at `0x0FE10000` | Main flash, `0x0`; the application follows it |
| Bootloader front end | Futurehome AA frames + XMODEM | Silicon Labs BGAPI UART DFU 1.10.3 |
| Upload | XMODEM blocks | `dfu_flash_upload` packets, GBL streamed through the parser |

So the MG12 method's steps 4–6 (re-flash stock, change one byte, patch stock into a memory reader) can't be used as they are. The first write to the application area loses the stock BGAPI image unless it was backed up over SWD first.

## What the bootloader should do, from the Gecko SDK

These come from Gecko SDK 4.4.6's bootloader source and Silicon Labs' docs. The chip's bootloader is the older 1.10.3. The two points marked **(hub)** were confirmed on the chip; the rest still need confirming.

**Layout.** On xG22 (SDID 205) the Gecko bootloader has no first stage. It sits in main flash at `0x0`, and the application starts at `0x6000`. Silicon Labs' memory-layout docs give 24 kB for the xG22 bootloader.

**The upload goes straight into the application area.** BGAPI UART DFU has no staging slot. Each `dfu_flash_upload` packet goes through the GBL parser, and every PROG tag is written in place:
- A write that starts on a page boundary erases that page first.
- Writes below the application start are silently dropped (`bootload_applicationCallback` bounds check). So an application GBL can't overwrite the bootloader.
- `dfu_flash_set_address` is a no-op kept for compatibility.

**What makes it reject an image.** Enforced encryption or signing is checked on the GBL header tag (`BOOTLOADER_ERROR_PARSER_FILETYPE`), before anything is written. A GBL with no PROG tag therefore tests both without touching flash. `dfu_flash_upload_finish` answers 0 only if the END CRC (and any required signature) checked out.

**(hub)** A plain GBL (header type 0) was accepted with `0x0000`, and the same GBL with a bad CRC got `0x0b03`. The stock application booted unchanged after both. So the bootloader enforces neither signing nor encryption ([details](original-radio-fw.md#firmware-update)).

**When it stays in the bootloader.**
1. After a system reset with a bootload reset cause: `BOOTLOAD`, `FORCE`, `UPGRADE` or `BADAPP`. This is how `system_reset(1)` and `bootloader_rebootAndInstall()` get there.
2. When GPIO activation is built in and the pin is asserted. Whether the stock build has it is unknown.
3. When the reset vector at `0x6004` is erased.
4. When `verifyApplication` fails:
   - the SP must point into RAM and the PC into application flash;
   - the `ApplicationProperties_t` signature rules apply, as on the MG12;
   - Series 2 additionally needs the bootloader's own properties to be present.

**(hub)** A UART break holding PA06 low across nRESET did not keep the stock chip in the bootloader. So GPIO activation, if built in, is not on PA06.

In cases 3 and 4 it sends `dfu_boot_failure` and then `dfu_boot`. **An erased or half-erased application therefore leaves the chip in DFU, where it can be flashed again.** The risk is an application that passes those checks and then hangs.

**Leaving DFU.** The Gecko SDK 4.4 bootloader handles only `system_reset` (class `0x01`). The 1.10.3 bootloader on the hub also takes `dfu_reset(0)` (`20 01 00 00 00`), which is what was tested. If an upload completed but failed verification, the reset is a `BADIMAGE` reset, and the existing application boots.

## Getting back into the bootloader

| Firmware on the chip | Way in | Status |
|---|---|---|
| Stock BGAPI 2.13.9 | `system_reset(1)` | `cube_radio.py bootloader efr32bg22`, tested on a hub |
| Silicon Labs HCI RCP (Gecko SDK 4.4) | HCI vendor command `0xFC18` (OGF `0x3F`, OCF `0x018`), no parameters, no reply | From the xG22 controller library. `hci_handleVendorSpecificCommand` jumps for `0xFC18` to `sl_bthci_enter_bootloader_mode`, which calls `bootloader_rebootAndInstall()`. `cube_radio.py` sends it; not tried on hardware. |
| Our RCP, hung | **Escape hatch, to be built:** a UART break across nRESET (see below) | Not built |
| Erased or invalid application | Already in DFU | From the SDK source |

**An escape hatch without a spare pin.** The host's UART0 TX drives the module's PA06 (its UART RX). An idle UART line is high. A break (`TIOCSBRK`) holds it low for as long as the host wants. So the firmware can do what the MG12 NCP does with PA4. First thing in `main()`, before any SDK initialisation, it:
1. enables PA06 as an input with a pull-up;
2. calls `bootloader_rebootAndInstall()` if PA06 stays low for 50 ms.

The host holds the break, pulses nRESET, and releases the break after about 2 s.

This doesn't swallow protocol bytes, unlike the magic-string idea dropped for the MG12. A normal start never sees a 50 ms low on RX. The stock bootloader ignores the break, so it won't get in the way (tested on a hub). The inspector firmware had to prove that PA06 reads low during a break before anything relied on the hatch; it did (below).

## What BlueZ needs

- **Firmware.** Gecko SDK 4.4.6 has the example `app/bluetooth/example/bt_rcp`, "Bluetooth - RCP". It is the Silicon Labs Link Layer with `bluetooth_hci_uart` and `bootloader_interface`. Its readme gives 115200 8N1 with no hardware flow control, but the `.slcp` sets `SL_UARTDRV_USART_VCOM_FLOW_CONTROL_TYPE` to `uartdrvFlowControlHwUart`. Our build must set flow control to none, because no RTS or CTS is routed.
- **Pins.** USART0 TX on PA05 and RX on PA06. HFXO and CTUNE come from the module's manufacturing tokens, as on the MG12; read them first.
- **Link quality without flow control.** H4 has no retransmission, so a dropped byte desynchronises the stream. 115200 without flow control is how the RCP example ships, but sustained scanning at that rate should be load-tested. A higher baud needs the bootloader to stay reachable: it always runs at 115200, and `cube_radio.py` already tries the RCP at 115200 and 460800.
- **Host side.** HAOS has no kernel serdev binding for a generic H4 controller on this UART. A systemd unit in `haos-overlay` would run `btattach -B /dev/ttyS0 -P h4 -S 115200 -N` (`-N`: no flow control) before `bluetooth.service`. The address comes from the chip, or from the vendor command `ll_hciCmdSiliconLabsSetPublicAddress`.
- **DFU from BlueZ.** Stop `btattach`, then use `cube_radio.py bootloader efr32bg22`, which sends `0xFC18`. `hcitool cmd 0x3f 0x018` does the same.

## Open decisions

### 1. Checks with nothing written: done

These ran on a hub on 2026-12-04. The chip was on stock 2.13.9 before and after each one, with the same hash.

| Check | Result |
|---|---|
| `cube_radio.py detect`, `bootloader efr32bg22`, `detect` again, `run efr32bg22` | Stock → `dfu_boot` 1.10.3 → reported as `bgapi-dfu` → `dfu_reset(0)` → stock `system_boot` |
| [`bg22_probe.py break-reset`](../../tools/radio/bg22_probe.py), break held 1 s and 3 s after nRESET | Application booted both times; no entry on PA06 low |
| `bg22_probe.py nowrite-gbl` (plain header, APPLICATION, END) | Upload and finish `0x0000`: unsigned, unencrypted GBLs are accepted |
| `bg22_probe.py nowrite-gbl --bad-crc` | Upload and finish `0x0b03`: the CRC is checked |

### 2. The stock application: back it up over SWD, or let it go (chosen: inspector, no backup)

The first image that writes to the application area destroys the stock BGAPI NCP. Futurehome never used it, and Silicon Labs' SDK can build an equivalent NCP. But it is the only image known to work on this board, and it can't be got back.

- **Option A, SWD backup first.** Open the hub, find the module's SWCLK/SWDIO (PA01/PA02 on xG22) and reset pads, and read with the probe used for the MG12. This gives a full flash image: bootloader, stock app, and the manufacturing tokens with CTUNE. It also tells straight away whether debug access is locked, and the part number from DEVINFO. Read-only, so it is no risk to the chip, but the most work.
- **Option B, no backup.** First flash our own minimal "inspector" firmware. It is built to fail safe:
  - its GBL is written in an interruption-safe order (below);
  - it checks the PA06 hatch first thing;
  - it handles `system_reset(1)` for DFU.

  It reports DEVINFO, the debug-lock state, the manufacturing tokens, and the first 24 kB (the bootloader) over the UART. The bootloader dump then settles the questions in [open questions](original-radio-fw.md#chip-bootloader-and-flash-read-back-from-memory) (now answered). Then the RCP goes on top.

Either way, **an interruption-safe GBL order**:
1. A PROG tag over the first application page, with the reset vector word left `0xFFFFFFFF`. This erases the page.
2. The rest of the image.
3. A last 4-byte PROG tag at `0x6004` with the real reset vector. It doesn't start on a page boundary, so the page isn't erased again.

If anything stops before step 3, the reset vector is still erased, and the bootloader stays in DFU.

`gbl.py create --vector-last` writes this order. `cube_radio.py flash efr32bg22` refuses any GBL that does not use it. It also refuses images with tags other than header, application, program and end, a header type other than 0, or writes outside 0x6000-0x58000.

The inspector is bare metal: no SDK initialisation, no radio, about 5 kB. It is linked at 0x6000.
- Its reset handler checks PA06 (pull-up, 2 ms settle). If PA06 is low for 50 ms, it writes the Gecko reset cause `0xF00F0202` to 0x20000000 and resets into the bootloader. It does this before anything else runs. The timing uses bounded loops, not the DWT cycle counter: that counter may not run in secure state on a debug-locked part.
- It answers BGAPI `system_hello` and `system_reset` (mode 1 enters DFU).
- It has two commands in class 0xFF: identify, and peek (up to 128 bytes, any mapped address). It never writes flash.
- A fault resets the chip.

Once the HCI RCP was installed, the inspector and `cube_radio.py inspect` were removed from the tree: a new hub goes from stock straight to the RCP, and the facts the inspector read are in [original-radio-fw.md](original-radio-fw.md). They are kept at the git tag [`archive/efr32bg22-inspector`](https://github.com/stevew817/cube2v0-haos/tree/archive/efr32bg22-inspector/tools/radio/firmware/efr32bg22/inspector).

### 3. What recovers the chip if all else fails

SWD (PA01/PA02 on xG22). Debug access is **not locked** on the second unit (read by the inspector, 2026-12-04), so SWD can rewrite the application area. Never use AAP or DCI device erase or the debug-lock commands.

## Done so far

- `cube_radio.py`:
  - `detect` recognises the BGAPI UART DFU bootloader;
  - `bootloader efr32bg22` enters DFU from stock BGAPI or an HCI RCP;
  - `run efr32bg22` leaves it, and reports a missing or invalid application.

  Offline tests cover each against a simulated bootloader (`Bg22Bootloader` in `test_cube_radio.py`). The stock paths were run on a hub; the HCI path was not.
- The commands above and [`bg22_probe.py`](../../tools/radio/bg22_probe.py) were run on a hub; results are in [Checks with nothing written](#1-checks-with-nothing-written-done).
- `flash efr32bg22` uploads a checked vector-last GBL in 128-byte `dfu_flash_upload` packets, then finishes and starts the application. `bootloader efr32bg22 --via hatch` uses the UART-break hatch, and `auto` falls back to it. `inspect efr32bg22 [--dump DIR]` (removed since, with the inspector) read the following through the inspector:
  - part, EUI and CTUNE;
  - the VSE mailbox's debug-lock bits;
  - the bootloader's main table.

  Offline tests (`Bg22Gbl`, `Bg22Flash`) cover the GBL refusals and a power cut after every upload packet. In each case the chip either still has its old application untouched, or stays in DFU.
- **On the hub (2026-12-04, second unit): the inspector replaced the stock NCP.**
  - `flash efr32bg22` entered DFU through `system_reset(1)`, uploaded 42 packets, and the bootloader accepted the image and booted it.
  - The flash read back matches the built binary byte for byte.
  - `inspect` results are in [original-radio-fw.md](original-radio-fw.md#chip-bootloader-and-flash-read-back-from-memory): debug unlocked, application area 0x6000-0x58000 as assumed, no CTUNE stored.
  - **The escape hatch works:** `bootloader --via hatch` (UART break across nRESET) put the inspector into DFU.
  - `bootloader` (auto, `system_reset(1)`) and `run` both work from the inspector.
  - A plain nRESET with the line idle boots the inspector normally, so the hatch does not fire by itself.
  - `/dev/ttyS0` corrupts received frames over 32 bytes. Inspector peeks therefore use 26-byte blocks, each read twice. Uploads are not affected: they go host to chip, and the bootloader checks the GBL CRC.

- **HCI RCP on the hub (2026-12-05, second unit, image 18.5.0-alpha.2 with the UART DMA fix).**
  - **The firmware:** [`tools/radio/firmware/efr32bg22/hci-rcp`](../../tools/radio/firmware/efr32bg22/hci-rcp). It is Gecko SDK 4.4.6 `bt_rcp` with these changes:
    - USART0 on PA05 (TX) and PA06 (RX), 115200 baud, no flow control;
    - no `board_control`;
    - the DCDC in bypass, because whether the board has the inductor is unknown and bypass is safe either way;
    - LFRCO as the low-frequency clock, because the SDK picks it when there is no LFXO component;
    - the default HFXO CTUNE (140), because the chip stores none;
    - the PA06 escape hatch before `sl_system_init()`.

    The image is 132 kB, written with the reset vector last.
  - **Flashing:** `flash efr32bg22` from the inspector took 35 s. `detect` then reports an HCI 5.4 controller from Silicon Labs with address `04:0D:84:xx:xx:xx`.
  - **Recovery:** from the RCP, both `bootloader` (vendor command `0xFC18`) and `bootloader --via hatch` reach DFU, and `run` comes back each time.
  - **BlueZ:** `modprobe hci_uart`, then `btattach -B /dev/ttyS0 -P h4 -S 115200 -N`, then `systemctl start bluetooth`.
    - `hci0` comes up and running, and `bluetoothctl list` shows it.
    - A 20 s LE scan found 18 devices (RSSI -61 to -80 dBm) in 1,844 events, with no RX errors.
    - `-N` is required. Without it, btattach turns on RTS/CTS, the unwired CTS blocks the host's TX, and the HCI Reset times out (`Opcode 0x0c03 failed: -110`).
    - "Can't read local name" and "unexpected cc 0x0c14" are harmless: that is a BR/EDR command, and this controller is LE-only.
  - **Home Assistant:** HA lists adapters at startup and later only on USB hotplug, so it saw the UART adapter after `ha core restart`. Its `bluetooth_adapters` library then reports `hci0`: UART, Silicon Laboratories, powered, passive scan.

## Next

- **Attach at boot: in the image, not yet booted.** `cube2v0-eu-radios.service` ([hardware.md](../hardware.md#radio-services-at-boot)) detects the RCP and starts `cube2v0-eu-hci-uart@ttyS0`, which runs `btattach ... -N` and then BlueZ. It leaves `/dev/ttyS0` alone when the chip runs other firmware.
  - Run from `/run/systemd/system` on the hub (2026-12-05), the unit found the BG22's `hci-rcp` and the MG12's `spinel`, and brought up `hci0` and BlueZ in about 4 s.
  - Still to check: that it does this at boot before the Supervisor, with HA then finding the adapter without a Core restart.
- **Higher baud rate.** Try 460800 or more once the link is proven over time. Advertising reports at 115200 are about 11 kB/s.

## The ttyS0 receive corruption

**What it is.** UART0 (`ff110000.serial`, `/dev/ttyS0`) is a DesignWare 8250 with a 64-byte FIFO. The SoC device tree gives it PL330 DMA (`dma-names = "tx", "rx"`). While the port is open, the DMA engine shows `dma0chan2 ff110000.serial:tx` and `dma0chan3 ff110000.serial:rx`. `/proc/tty/driver/serial` counts no overruns or framing errors. Bytes are not lost: a few come back as a copy of earlier bytes, and the length stays right.

**Where it happens.** The bad bytes start exactly at the RX FIFO trigger level. The kernel sees a 16550A, so `rx_trig_bytes` 4, 8 and 14 select the DW UART's ¼, ½ and "2 short of full" triggers: 16, 32 and 62 bytes. The test read 0x8000-0xA000 through the inspector against verified data (2026-12-04, 115200 baud):

| `rx_trig_bytes` | Hardware trigger | Bad 134-byte frames | Bad 64-byte frames | First bad byte |
|---|---|---|---|---|
| 1 | 1 | all (timeouts) | all | — |
| 4 | 16 | 7/64 | 142/142 | 16 |
| 8 (default) | 32 | 17/64 | 11/142 | 32, 64, 96 |
| 14 | 62 | 1-5/64 | 0/142 | 62-63 |

Frames of 32 bytes or less were always clean at the default trigger. So the data goes wrong where the RX-threshold interrupt hands over to the RX DMA transfer. A higher trigger only makes it rarer.

**The fix.** Run the UARTs in PIO, which costs nothing at 115200-460800 baud. The board DTS patch deletes `dmas` and `dma-names` from uart0, uart1 and uart2. At port open, `serial8250_request_dma()` then fails, and the driver logs "failed to request DMA", sets `up->dma = NULL` and uses PIO (Linux 6.18 `8250_port.c`, `serial8250_do_startup`). Merged in pull request #2 and released in 18.5.0-alpha.2.
- A DT change in the base DTB reaches every install. An overlay only reaches hubs whose `haos-config.txt` lists it.
- The patch applies to Linux 6.18.58, and the only DTB change is the six removed properties.
- **Verified on the hub (2026-12-05, release 18.5.0-alpha.2):**
  - None of the three serial nodes has `dmas`.
  - Opening ttyS0 logs "ff110000.serial: failed to request DMA", and the DMA engine lists no serial channels.
  - 768 single 128-byte inspector reads (0x8000-0x10000, three passes) all matched verified data, in 17 s. Before, at the same trigger level, about a quarter of them were bad.

`cube_radio.py` still reads in 26-byte blocks, each twice, so it also works on images without the fix.

UART1 (`/dev/ttyS1`, the ZGM130S) had DMA set up the same way and is covered by the same change; its corruption was not measured.
