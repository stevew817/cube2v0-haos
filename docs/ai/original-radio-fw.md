# Original radio firmware

Versions read from a running Cube-2v0-EU. The Zigbee coordinator protocol was recovered from the stock adapter (`zigbee-ad` 2.5.33, a static ARMv7 binary). Power overlays and pin numbers are in [Hardware](../hardware.md). The three radios stay unpowered until their power-on overlay is applied.

## BLE

EFR32BG22 on UART0, `/dev/ttyS0`, 115200 8N1, no RTS/CTS. It speaks Silicon Labs BGAPI. HCI Reset, H5 SYNC, a CPC reset sequence, ASH RST, and the Zigbee `AA` ping got no response in those protocols.

| Item | Value |
|------|--------|
| Stack | 2.13.9, build 405 |
| Bootloader | `0x010a0003` (1.10.3) |
| Hardware | `0x0001` |
| Version hash | `0xbf5b01a7` |
| Public address | `4C:5B:B3:08:12:EB` on one unit, `04:0D:84:xx:xx:xx` on another |

Both units ran the identical image (same version, build and hash). Only the address, which comes from the chip, differs.

`nRESET` is GPIO2_C2, active low, pulled up on the module. Leave it released (input / pull none) except for a short low pulse. Power enable is GPIO2_C1, active high at the module. On the unit that was read the base device tree still owned that line as active-low and held it low, so the module was off until the pin was driven high. It was driven low again after the read.

### Frame format

A frame is a 4-byte header and then the payload. The header is one little-endian word.

| Field | Meaning |
|-------|---------|
| Byte 0, bits 7–3 | Message type. `0x20` is a command or a response. `0xa0` is an event. |
| Byte 0, bits 2–0 | Payload length, bits 10–8. |
| Byte 1 | Payload length, bits 7–0. |
| Byte 2 | Class. System is `0x01`. |
| Byte 3 | Message id. |

A response repeats the command's class and message id and carries its own length. `system_hello` returns a `uint16` result (`0x0000` on success). A command id from a newer BGAPI, `system_get_version` (`20 00 01 1b`), comes back with result `0x0183` (not implemented). The version on this firmware is the boot event, not that command.

### Boot event

Reset emits `system_boot` and nothing else. The captured frame was `a0 12 01 00 02 00 0d 00 09 00 95 01 03 00 0a 01 01 00 a7 01 5b bf`.

The 18-byte payload is little-endian: `uint16` major, minor, patch, build, then `uint32` bootloader, `uint16` hardware, `uint32` hash. Bootloader is `(major << 24) | (minor << 16) | patch`.

### Commands

| Command | Frame | Response |
|---------|--------|----------|
| `system_hello` (`0x00`) | `20 00 01 00` | `20 02 01 00 00 00` |
| `system_get_bt_address` (`0x03`) | `20 00 01 03` | `20 06 01 03 eb 12 08 b3 5b 4c` |

The address payload is the six bytes least-significant byte first, so `eb 12 08 b3 5b 4c` is `4C:5B:B3:08:12:EB`.

### Firmware update

The Gecko bootloader is the BGAPI UART DFU variant, version 1.10.3. Tried on a hub:

| Step | Host sends | Chip answers |
|------|-----------|--------------|
| Enter DFU | `system_reset(1)`: `20 01 01 01 01` | `dfu_boot` event `a0 04 00 00 03 00 0a 01` (bootloader `0x010a0003`) |
| Leave DFU | `dfu_reset(0)`: `20 01 00 00 00` | `system_boot` event of the 2.13.9 application |

In DFU the bootloader answers only the DFU class and `system_reset`. `system_hello` gets no answer. `dfu_flash_set_address(0)` (`20 04 00 01 00 00 00 00`) answers `20 02 00 01 00 00`, so `cube_radio.py` uses it to tell that the bootloader is listening. The stock application answers the same command with `0x0181` (`wrong_state`).

An upload is `dfu_flash_upload` (`0x00 0x02`, payload a length byte and up to 255 bytes of GBL) repeated, then `dfu_flash_upload_finish` (`0x00 0x03`), then `dfu_reset(0)`.

**What the bootloader accepts.** The upload was tried on a hub with GBLs that carry no PROG tag, so nothing was written to flash ([`bg22_probe.py nowrite-gbl`](../../tools/radio/bg22_probe.py)):

| GBL | `dfu_flash_upload` | `dfu_flash_upload_finish` | After `dfu_reset(0)` |
|---|---|---|---|
| HEADER_V3 type 0 (plain: unsigned, unencrypted), APPLICATION, END with the right CRC | `0x0000` | `0x0000` | Stock 2.13.9 boots, same hash |
| The same with the END CRC inverted | `0x0b03` | `0x0b03` | Stock 2.13.9 boots, same hash |

`0x0b03` is BGAPI's image checksum error. So this bootloader:
- enforces neither signed nor encrypted GBLs, since the parser checks both on the header tag;
- checks the GBL's CRC, and `finish` answers 0 only for an image that checked out;
- starts the existing application after a rejected upload.

**No entry pin on PA06.** The host held a UART break on UART0 TX, which keeps the module's PA06 (its UART RX) low. It held it from 0.1 s before an nRESET pulse until 1 s, and then 3 s, after it ([`bg22_probe.py break-reset`](../../tools/radio/bg22_probe.py)). Both times the application booted and answered `system_hello`. If the bootloader has GPIO activation, it is not PA06 low. Whether PA06 reads the break was not seen, because the stock application ignores the pin.

The stock Futurehome software never used this chip. Its udev rules name `ttyS0` `debug-tty`, and no service opens it.

### What the stock rootfs has for this chip

Nothing that programs or drives it. The stock rootfs backup was searched in two ways:
- **By directory:** `/usr/share/futurehome`, `/var/lib/futurehome`, `/etc/futurehome`, `/opt`, `/root` and the apt cache.
- **By raw bytes:** the whole image was scanned for GBL headers (`EB 17 A6 03`) and for `BG22`, `EFR32BG`, `BGAPI` and `ncp-empty`.

Every GBL on it is Zigbee:
- the two `gecko_ncp.gbl` files and a third copy in `zigbee-selftest/firmware/`;
- the OTA files for Zigbee end devices in `zigbee-ad/ota/`;
- the images packed inside the cached `zigbee-ad` packages.

The `BG22` byte hits are inside font data. So there is no stock Bluetooth image to flash back.

Other references to the chip or its lines:
- **udev:** `fh-hardware/cube-2v0/71-internal-ttys.udev.rules` adds the `/dev/futurehome/debug-tty` link to `ttyS0`.
- **factory-tool:** `/usr/bin/factory-tool` (Go, module `github.com/futurehomeno/FactoryTool`) is the only program that names `/dev/futurehome/debug-tty`. It has a `main.sendSerial` function and no BGAPI or Bluetooth strings, so it writes something out of that port during factory test. What it sends was not worked out.
- **fh-gpio:** `fh-gpio/hubs/cube-2v0-eu` knows one line, `zigbee-rst` (GPIO 32). Nothing drives the BG22's nRESET or power enable.

### Wiring

From the board support package README and device tree:

| Module pin | SoC line | Notes |
|---|---|---|
| PA05 (UART TX) | UART0 RX (SoM pin 57, TP53) | |
| PA06 (UART RX) | UART0 TX (SoM pin 56, TP54) | |
| nRESET | GPIO2_C2 (SoM pin 118, TP16, pad `BT_RESET`) | Pulled up on the module |
| Supply enable | GPIO2_C1 (SoM pin 117) | Active high |

No RTS or CTS is routed from the SoM. No other module pin is known to reach a SoC GPIO; nothing like the EFR32MG12's PA4–GPIO1_A3 link has been found. The Futurehome pin map lists no such line, and neither does the device tree.

### Chip, bootloader and flash, read back from memory

The stock application and the DFU bootloader have no memory read. These values were read on 2026-12-04, from the second unit, after its stock application was replaced (see [updating-to-bluetooth-HCI.md](updating-to-bluetooth-HCI.md)). The bootloader, DEVINFO, user data and the rest of flash were untouched by that.

| Item | Value |
|------|--------|
| Part | EFR32BG22C224 (DEVINFO), production revision 26, 512 kB flash, 32 kB RAM. A chip on the board, not a module: the DEVINFO module fields are blank. |
| EUI-64 | `04:0D:84:FF:FE:..`, derived from the Bluetooth address (EUI-48) |
| Debug access | Not locked. VSE 0x01010206 reports the debug-port lock not applied, device erase enabled, secure debug disabled. |
| Crystal trim | None stored. The user-data page's CTUNE token is `0xffff`, and NVM3 holds no token either, so the firmware uses the default. |
| Bootloader | Gecko bootloader 1.10.3, 0x3308 bytes at 0x0, main table at 0x3054 |
| Application area | 0x6000-0x58000 (startOfAppSpace / endOfAppSpace) |
| Bootloader capabilities | `0x001000f0`: bootloader upgrade, GBL, GBL signature, GBL encryption, communication. No enforced signature, encryption or secure boot. |
| Stock application | 0x6000 to about 0x34a00 (about 190 kB) |
| NVM3 | 3 pages at 0x50000-0x56000, with page headers and at most one small object |
| Free | 0x36000-0x50000, and 0x56000-0x80000 (outside the application area) |

The flash dump is in `backup-oem/` and is not in this repository. Its first 8 kB page is lost, because the replacement image was written over it.

**The host UART corrupts long replies.** `/dev/ttyS0` on the hub sometimes corrupts received frames longer than 32 bytes. A few bytes at a 32-byte boundary come back as a copy of the frame's first bytes, and the length stays right. This hit about 40% of 64- and 134-byte frames, and none of 948 frames of 32 bytes. Host-to-chip traffic was not seen to suffer. The stock NCP's events are short, which may be why it never mattered. Anything that reads bulk data from this chip must use short frames or check its data. The cause is the host's UART DMA, not the chip: see [updating-to-bluetooth-HCI.md](updating-to-bluetooth-HCI.md#the-ttys0-receive-corruption).

## Z-Wave

ZGM130S on UART1, `/dev/ttyS1`, 115200 8N1, no RTS/CTS. It speaks the Z-Wave Serial API.

| Item | Value |
|------|--------|
| Version string | `Z-Wave 7.11` |
| Library type | `0x07` (bridge controller) |
| Protocol | 7.11.0, type `0x00` (Z-Wave) |
| Serial API | 7.0 |
| Manufacturer / product | `0x0000` / type `0x0004`, id `0x0004` |
| Build id | ASCII `0123456789ABCDEF` (placeholder, not a git hash) |

A frame is `SOF (0x01)`, length, type, command, parameters, checksum. Length counts every byte after itself, including the checksum. The checksum is `0xFF` XOR each of those bytes. `ACK` is `0x06`, `NAK` is `0x15`, `CAN` is `0x18`. The host must send `ACK` before the next command. A new command with the previous response still unacknowledged returns `CAN` and a retransmit of that response.

Requests used:

| Command | Frame |
|---------|--------|
| GET_VERSION (`0x15`) | `01 03 00 15 E9` |
| GET_SERIAL_API_CAPABILITIES (`0x07`) | `01 03 00 07 FB` |
| GET_PROTOCOL_VERSION (`0x09`) | `01 03 00 09 F5` |

GET_VERSION came back as `06 01 10 01 15` plus `Z-Wave 7.11`, a `0x00`, library `0x07`, and checksum `0x97`.

### Firmware update

The capability bitmask from GET_SERIAL_API_CAPABILITIES includes `FUNC_ID_AUTO_PROGRAMMING` (`0x27`), and does not include `FUNC_ID_ZW_FIRMWARE_UPDATE_NVM` (`0x78`). `0x27` gets no Serial API response. The module ACKs it and restarts into a stock Gecko bootloader with the UART XMODEM menu at 115200:

```text
Gecko Bootloader v1.7.1
1. upload gbl
2. run
3. ebl info
BL >
```

Tried on a hub: `01 03 00 27 DB` printed the menu, and `2` started the application again. The application then sends SERIAL_API_STARTED (`0x0A`) and retransmits it until the host ACKs. A host that drops that frame unacknowledged gets CAN (`0x18`) in reply to its next requests. `1` would start an XMODEM-CRC upload of a GBL file. The upload was not tried. Whether this bootloader requires signed or encrypted GBLs is not known.

The stock software installs Silicon Labs' Z/IP Gateway 7.15.402 and its `zw_programmer`. `zw_programmer -s <tty> -p <file>.gbl` does this sequence for 700-series chips. `-a` is for a chip already in Auto Programming mode. `fh-zw-flash` in the stock image is for the 500-series chip on the Cube-1. It programs Intel hex files over 64 sectors.

## Zigbee

EFR32MG12 behind the CP2102N (`10c4:ea60`). Open the port from `/dev/serial/by-id/` rather than `ttyUSB0` or `ttyUSB1`: those two swap across boot, and the CH340 on the other USB serial port is the CFG UART, not this radio.

The coordinator firmware on the chip speaks the framed protocol below. EZSP/ASH frames get no response.

| Item | Value |
|------|--------|
| Port settings | 115200 8N1 |
| Flow control | Wired, but unused by the stock firmware (keep termios `CRTSCTS` off) |
| Firmware | 1.15.3 |
| Ping status | `0x04` (ready) |

The stock firmware ignores RTS and CTS; its UART is set up with no flow control. Leave termios `CRTSCTS` off. The CP2102 CTS bit reads clear the whole time, including while the coordinator is transmitting. With `CRTSCTS` set, the CP2102N enforces CTS itself: the kernel's output queue empties, but the request never reaches the coordinator and nothing answers. That is because the stock firmware leaves the module's RTS pin disabled.

**Wiring between the CP2102N and the module.** This was measured with a stock image whose `tx-power` handler (`0x000b`, at `0x1b1a4`) was patched into a 32-bit write to peripheral registers, next to the memory read below. Every module pin was read with pull-up and pull-down, read while the host toggled its lines, and driven while the host read its inputs. The method is in [radio-fw-investigation-method.md](radio-fw-investigation-method.md#6-map-the-wiring-with-a-patched-stock-image).

| CP2102N line | Module pin | Direction | Polarity |
|---|---|---|---|
| TXD / RXD | PA1 (RX) / PA0 (TX) | | |
| RTS | PA2 | CP2102N → module | Active low: TIOCM RTS set drives PA2 low |
| CTS | PD15 | Module → CP2102N | Active low: PD15 low reads as CTS set. With PD15 disabled, CTS reads clear. |
| DTR, DSR, DCD, RI | none | | No module pin followed DTR, and no module pin drives DSR, DCD or RI. |

The test covered every module pin except PA0/PA1 (UART), PF0/PF1 (SWD) and PF2 (SWO). Apart from PA2, which the CP2102N's RTS drives, every one of those pins read as floating against the module's internal pull-up and pull-down. Nothing else on the board holds them.

`nRESET` is GPIO1_A0, active low, pulled up on the module. Leave it released (input / pull none) except for a short low pulse. Boot on the unit that was read emitted, in order, SoC booted (`0x0005`, payload `00`), a debug string (`0x0c06`, length-prefixed `nvmDevBitmask`), and Network ready (`0x0107`, payload `00`).

On one hub (HAOS 19.0.dev0, up 6 hours) the coordinator answered nothing at
all, including ping, with RTS asserted. A single `nRESET` pulse brought it back
with the normal boot trace, and it then answered every request, including after
closing and reopening the port. Resetting it with the port closed did not make it
silent again. A stray `AA FF` start did not wedge the parser either: it answered
the next ping and logged `len_Err`. The cause is not known. A power cycle of the
hub was not tried.

### Frame format

```text
AA  LEN  HDR  SIG  PAYLOAD  CSUM
```

| Field | Meaning |
|-------|---------|
| `AA` | Start |
| `LEN` | Payload length. Header and checksum are not included. Total size is `5 + LEN`. |
| `HDR` | Top 3 bits are the frame kind. Low 5 bits are signature bits 12–8. |
| `SIG` | Signature bits 7–0. |
| `PAYLOAD` | `LEN` bytes. |
| `CSUM` | `(-sum of every preceding byte) & 0xFF`, including `AA`. |

Frame kinds in `HDR`:

| Bits | Value | Direction |
|------|--------|-----------|
| `001` | `0x20` | Host request |
| `010` | `0x40` | Coordinator response |
| `100` | `0x80` | Unsolicited event |

A request for signature `S` is `HDR = 0x20 | ((S >> 8) & 0x1F)`, `SIG = S & 0xFF`. Every signature in the table below fits in those 13 bits.

The coordinator answers a request in two frames. First an SoC Ack event (`0x000d`): payload byte 0 is `0x00` when the request was accepted, and bytes 1–2 repeat the request signature (high byte, then low byte). Then the response, with kind `0x40` and the same signature. That SoC Ack event is the acknowledgement; there is no extra `0x06` on this link.

Ping, empty payload: `AA 00 20 00 36`. The ready response is `AA 01 40 00 04 11`.

Version, empty payload: `AA 00 20 02 34`.

### Ping and version payloads

Ping payload is one status byte.

| Status | Meaning |
|--------|---------|
| `0x04` | Ready. The adapter treats this as the normal state. |
| `0x98` | The bootloader is running (see [Firmware update](#firmware-update-2)). |
| other | Unknown to the adapter. |
| empty | No status byte. |

Version payload on a successful read is 9 bytes. Byte 0 is `0x00`. Bytes 3, 4 and 5 are the firmware major, minor and patch. On the hub that was read the payload was `00 02 04 01 0f 03 06 09 02`, so the firmware is 1.15.3. The same layout in an older adapter log (`00 02 04 01 08 0d 06 09 02`) was reported as 1.8.13. Bytes 1–2 (`02 04`) and bytes 6–8 (`06 09 02`) were the same in both reports. The adapter copies bytes 1 through 8 into consecutive fields and only treats bytes 3–5 as the firmware triplet it compares with its `fw_version` file.

Sending a request with kind `000` (HDR without `0x20`) still gets a response, but the status byte is `0x85` and the version payload is not returned.

### Firmware update

The application and the bootloader both speak the frame format above. Entry, the transfer, and exit come from `zigbee-ad` 2.11.11 (`ncp/soc`: `StartBootloader`, `dfuStartReq`, `uploadXmodem`, `calculateFrames`, `sendBin`, `waitDfuResult`, `mainStartReq`). The whole sequence was run on a hub with the stock 1.15.3 `gecko_ncp.gbl` (SHA-256 `a2c51db8…bee284`), the version the chip was already running. All 2532 blocks were ACKed with no retries in 52 s, EOT was ACKed, and `SoC DFU result` came back `00`. The application then booted and reported 1.15.3. Because the image was the one already on the chip, this run alone did not show that flash was rewritten. A second run with a modified image did, as described in [Modified-image test](#modified-image-test).

1. **Enter.** Request `SoC Booloader start` (`0x0006`). The application sends the SoC Ack and response status `00`, restarts, and the bootloader sends `SoC Bootloader ready` (`0x000a`, payload `00`) about three times. From then on ping answers `0x98`, with no SoC Ack event first. Version gets no answer. A ping in the first couple of seconds after entry was once unanswered.
2. **Start.** Request `SoC DFU start` (`0x0007`). The adapter then waits 200 ms.
3. **Transfer.** Plain XMODEM-CRC, outside the frame format. Wait for `C` (`0x43`). Each packet is `01`, block number `n`, `255 - n`, 128 data bytes, and a CRC-16/XMODEM. A short final block is padded to 128 bytes. The bootloader answers each packet with ACK (`06`), NAK (`15`) or CAN (`18`). The adapter retries up to ten times. End with EOT (`04`).
4. **Result.** The bootloader sends `SoC DFU result` (`0x0008`), an event (`0x80`). The adapter's errors for a failed upload are named after the Gecko bootloader's XMODEM errors (no SOH, packet number, packet sequence, duplicate packet, CRC high or low byte). Its GBL parser errors (CRC, file type, key, unknown tag, version) are named the same way. So the payload is a Gecko bootloader parser status.
5. **Leave.** Request `SoC Main start` (`0x0009`). The bootloader answers status `00` with no SoC Ack. The application then boots and sends its usual events. A `SoC Main start` sent 3 s after the DFU result was not answered. The next one was. Retry requests to the bootloader rather than giving up on the first silence.

#### How the application enters the bootloader

The application's command table is at `0x47844`. Each 12-byte entry holds a name pointer, a handler and an argument spec. The entries include `ping`, `reset`, `version`, `time`, `factory-new` and `update-fw`. The `update-fw` handler, at `0x1b218`, serves `0x0006`. It does three things:

1. It sends the response: kind `0x40`, signature `0x0006`, status `00`.
2. It calls `0x21908`, which spins until the USART0 transmit queue is empty and the transmitter is idle. That is Gecko `COM_WaitSend` on port `0x20`, COM_USART0.
3. It tail-calls `0x9918`, which does the following:

```
*(uint32_t *)0x20000000 = 0xF00F0202;  // BootloaderResetCause_t { reason = 0x0202 BOOTLOAD, signature = 0xF00F }
RMU->CMD  = RMU_CMD_RCCLR;              // 0x400E5008 = 1
RMU->CTRL = (RMU->CTRL & ~0x700) | 0x400;
NVIC_SystemReset();                    // AIRCR = 0x05FA0004 | PRIGROUP
```

This is Gecko SDK `bootloader_rebootAndInstall()` from `btl_interface.c`. The application doesn't call into the bootloader, and it reads no pin. It leaves the standard Gecko reset cause in the first word of RAM and resets. The Futurehome bootloader is therefore a Gecko bootloader core that honours the standard reset-cause mechanism; the AA framing is only its front end.

#### Modified-image test

One byte of the stock 1.15.3 image was changed, and the GBL end CRC was recomputed. The changed byte is the patch-version byte of the version response. The handler builds the response from literals at `0x1b0e8` (`00 02 04 01`) and `0x1b0ec` (`0f 03 06 09`) plus an immediate `02`. The byte at `0x1b0ed` went from `03` to `63`.

`cube_radio.py flash` sent the changed image, and the bootloader returned `00`. The application then reported version payload `00 02 04 01 0f 63 06 09 02`, which is 1.15.99. Flashing the stock image put 1.15.3 back.

This shows four things:
- The bootloader really rewrites the application.
- It accepts an image that Futurehome did not build.
- It checks neither an application CRC nor a signature at boot.
- Entry, transfer and exit work for an image other than the one already on the chip.

The GBL has no signature tag, its header type is 0, and the application's `ApplicationProperties_t` at `0x49A04` has `signatureType` 0 and no certificate. That struct is version 1.1, with app type 1, version 0 and an all-zero product ID. Its pointer sits in AAT word 13.

For recovery the adapter also pulses nRESET through `fh-gpio-set zigbee-rst 0|1`, which is GPIO 32 (GPIO1_A0).

The image is a GBL: `/var/lib/futurehome/zigbee-ad/firmware/gecko_ncp.gbl`, with `fw_version` (`1.15.3` in adapter 2.12.18) next to it. That file and an older copy in `/root` (with `fw_version` `0.5.47`) are unsigned and unencrypted. Each has a header (version `0x03000000`), an application tag (type `0x01`, version 0, empty product ID), two erase-and-program tags (`0xFD0303FD`) at `0x00000000` (172 bytes) and `0x00000200`, and an end tag. The application is linked at address 0, as on Series 1 parts whose bootloader has its own flash region. It is an EmberZNet SoC application (`af-main-soc`) with Futurehome's serial layer, built on EmberZNet 6.9.2, the release in Gecko SDK 3.0.x. The stack version struct at `0x4eb30` reads `00 01 06 09 02 00 aa`: build `0x0100`, 6.9.2.0, GA. Bytes 6–8 of the version response, `06 09 02`, are the same three numbers. Its source paths include `zigbee-fw/protocol/zigbee/app/framework`.

#### The bootloader and the chip

The bootloader and the chip's information pages were read through the running application. The stock `time` handler (`0x0003`, at `0x1b0f0`) was patched into a 64-byte memory read, with the version set to 1.15.200 to mark the build. 688 reads took 17 s, and stock 1.15.3 was flashed back afterwards. The method is in [radio-fw-investigation-method.md](radio-fw-investigation-method.md#5-read-the-bootloader-and-the-chip-through-a-patched-stock-image).

**Chip.**
- **Part:** EFR32MG12P432F1024IM48. The DI `PART` word is `0x281c01b0`: family 28 (MG12P), device 432, production revision 40. `MSIZE` gives 1024 KB flash and 256 KB RAM. `PKGINFO` gives temperature grade 1 (−40 to 125 °C), package `M` (QFN) and 48 pins.
- **Debug lock:** none. The lock bits page at `0x0FE04000` is all `0xFF`, so the debug lock word is erased and SWD is not locked.
- **Calibration:** the user data page at `0x0FE00000` is erased except for `4c 01` at offset `0x100`. That is the manufacturing CTUNE token, `0x014C`.

**Bootloader layout.** It is a two-stage Gecko bootloader in the bootloader flash region:

| Stage | Location | Table |
|---|---|---|
| First stage | `0x0FE10000`, 2 KB | Magic `0xB00710AD`, version 1.7.0, points to the main stage at `0x0FE10800` |
| Main stage | `0x0FE10800`, `0x30E4` bytes | `0x0FE136B0`: magic `0x5ECDB007`, version `0x01070000` (Gecko bootloader 1.7.0), application space `0x00000000`–`0x00100000` |

The main stage's capabilities word is `0x001000F0`: bootloader upgrade, GBL, GBL signature and GBL encryption support, and COMMUNICATION. No enforce bit is set (upgrade signature, upgrade encryption, secure boot), and there is no storage capability.

**When it stays in the bootloader.** At reset, the main stage stays in the bootloader in three cases. Otherwise it jumps to the application.
1. The reset was a system-request reset and the reset cause at `0x20000000` carries signature `0xF00F` with reason `0x0202` (bootload), `0x0205`, `0x0208` (bad application) or `0x0209`.
2. The application's reset vector at `0x4` is erased (`0xFFFFFFFF`).
3. `verifyApplication` fails.

In cases 2 and 3 it records reason `0x0208`.

The GPIO-activation hook at `0x0FE11898` returns 0 unconditionally. The only GPIO setup in the whole bootloader is PA0 (push-pull, UART TX) and PA1 (input, UART RX). So no pin forces entry.

**What `verifyApplication` checks.**
- The initial stack pointer must lie in `0x20000000`–`0x20040000`.
- The reset vector must lie in application space, below 1 MB.
- If word 13 of the vector table points to a valid `ApplicationProperties_t` (by magic), `signatureType` decides the rest:
  - 0: valid.
  - 2: the CRC32 must match.
  - Anything else: an ECDSA-P256 signature is checked.

Secure boot is not enforced, so an application without `ApplicationProperties_t` also counts as valid.

**GBL tags the parser knows:** `HEADER_V3`, `BOOTLOADER`, `APPLICATION`, `METADATA`, `PROG`, `ERASEPROG`, `ENC_INIT`, `ENC_GBL_DATA`, `SIGNATURE_ECDSA_P256` and `END`. It does not know `PROG_LZ4`, `PROG_LZMA`, the ECDSA certificate tag or `VERSION_DEPENDENCY`.

#### Bootloader entry pins

PA4 is not an entry pin. GPIO1_A3, which goes to the module's PA4, was driven low, then high, across an nRESET pulse. It was held 0.2 to 1 s before the pulse and up to 3 s after. Each time the application booted normally and answered ping with `0x04`, and a newline got no Gecko menu. GPIO1_A3 reads high when released.

**PA4 wiring.** PA4 and GPIO1_A3 are connected both ways, so R154 is fitted. This was measured with the patched image:
- GPIO1_A3 driven 0/1/0 → PA4 read 0/1/0.
- PA4 driven 0/1 at both 1 mA and full drive strength → GPIO1_A3 read 0/1 each time.

With GPIO1_A3 as an input, PA4 follows the module's internal pull-up or pull-down. So nothing on the line pulls harder than that internal pull.

The stock application never touches PA4 either. Disassembly of both `gecko_ncp.gbl` images finds GPIO use in only three places:
- **UART driver:** USART0 location 0 (PA0 TX, PA1 RX). Its flow control type is none, so it configures no CTS or RTS pin.
- **Radio packet trace:** its pin settings stay zero in `.bss`, so it stays disabled.
- **SWO:** on PF2.

The bootloader reads no pin at reset either; see [The bootloader and the chip](#the-bootloader-and-the-chip).

### Command signatures

Names and signatures are the adapter's own table (`map` of 228 entries). The spelling of each name is as stored, including `SoC Booloader start`. There is no `0x000c`.

| Signature | Name |
|-----------|------|
| `0x0000` | SoC ping |
| `0x0001` | SoC reset |
| `0x0002` | SoC version |
| `0x0003` | SoC set time |
| `0x0004` | SoC factory new |
| `0x0005` | SoC booted |
| `0x0006` | SoC Booloader start |
| `0x0007` | SoC DFU start |
| `0x0008` | SoC DFU result |
| `0x0009` | SoC Main start |
| `0x000a` | SoC Bootloader ready |
| `0x000b` | SoC Tx Power |
| `0x000d` | SoC Ack |
| `0x0100` | Network info |
| `0x0101` | Network form |
| `0x0102` | Network open |
| `0x0103` | Network close |
| `0x0104` | Network set channel |
| `0x0105` | Network new device |
| `0x0106` | Network closed conf |
| `0x0107` | Network ready |
| `0x0108` | Network open secure |
| `0x0200` | Device info |
| `0x0201` | Endpoint info |
| `0x0202` | Device remove |
| `0x0203` | Device bind |
| `0x0204` | Device ping |
| `0x0205` | Device left |
| `0x0206` | Device update evt |
| `0x0207` | Device get update |
| `0x0300` | Basic mandatory attr |
| `0x0301` | Basic manu name |
| `0x0302` | Basic model id |
| `0x0303` | Basic optional attr |
| `0x0304` | Basic reset |
| `0x0400` | Identify info |
| `0x0401` | Identify command |
| `0x0402` | Identify query |
| `0x0403` | Identify event |
| `0x0500` | Door lock basic |
| `0x0501` | Door lock info |
| `0x0502` | Door lock settings |
| `0x0503` | Door lock security |
| `0x0504` | Door lock alarms |
| `0x0505` | Door lock set |
| `0x0506` | Usercode set |
| `0x0507` | Usercode get |
| `0x0508` | Usercode clear |
| `0x0509` | Usercode clear all |
| `0x050a` | Door lock event |
| `0x050b` | Deprecated: Usercode event |
| `0x050c` | Deprecated: Usercode get event |
| `0x050d` | Door lock attribute report |
| `0x050e` | Door lock bind request |
| `0x050f` | Door lock report config request |
| `0x0600` | On/Off info |
| `0x0601` | Set ON |
| `0x0602` | Set OFF |
| `0x0603` | On/Off Toggle |
| `0x0604` | On/Off event |
| `0x0605` | Toggle event |
| `0x0606` | On/Off default response event |
| `0x0607` | On/Off bind request |
| `0x0608` | On/Off report config request |
| `0x0609` | On/Off server event |
| `0x0700` | Level ctrl info |
| `0x0701` | Move to level |
| `0x0702` | Level ctrl move |
| `0x0703` | Level ctrl stop |
| `0x0704` | Move to level event |
| `0x0705` | Move event |
| `0x0706` | Stop event |
| `0x0707` | Level ctrl default response event |
| `0x0708` | Level ctrl bind request |
| `0x0709` | Level ctrl report config request |
| `0x070a` | Level ctrl server move to level event |
| `0x070b` | Level ctrl server move event |
| `0x070c` | Level ctrl server step event |
| `0x070d` | Level ctrl server stop event |
| `0x0800` | Thermostat info |
| `0x0801` | Thermostat settings |
| `0x0802` | Thermostat schedule |
| `0x0803` | Thermostat setpoint |
| `0x0804` | Thermostat AC info |
| `0x0805` | Setpoint set |
| `0x0806` | Setpoint get |
| `0x0807` | Mode set (thr) |
| `0x0808` | Mode get (thr) |
| `0x0809` | StateMachine get (thr) |
| `0x080a` | Thermostat event |
| `0x080b` | Thermostat get local temp |
| `0x080c` | Thermostat bind request |
| `0x080d` | Thermostat report config request |
| `0x0900` | Doorman config attribute |
| `0x0901` | Doorman set param |
| `0x0902` | Doorman integration mode |
| `0x0903` | Doorman add user |
| `0x0904` | Doorman delete user |
| `0x0905` | Doorman authentication event |
| `0x0906` | Doorman session event |
| `0x0907` | Doorman product data event |
| `0x0908` | Doorman alarm event |
| `0x0909` | Doorman user event |
| `0x090a` | Doorman arm event |
| `0x090b` | Doorman unknown tag event |
| `0x090c` | Doorman def rsp event |
| `0x0a00` | Color info |
| `0x0a01` | Color enhanced |
| `0x0a02` | Color primaries |
| `0x0a03` | Color add primary |
| `0x0a04` | Color point set |
| `0x0a05` | Move to color |
| `0x0a06` | Move to color event |
| `0x0a07` | Color default response event |
| `0x0a08` | Color bind request |
| `0x0a09` | Color report config request |
| `0x0b00` | Groups info |
| `0x0b01` | Add group |
| `0x0b02` | View group |
| `0x0b03` | Get group |
| `0x0b04` | Remove group |
| `0x0b05` | Remove all groups |
| `0x0b06` | Add group identifying |
| `0x0c00` | Dbg dev list length |
| `0x0c01` | Dbg dev list bitmask |
| `0x0c02` | Dbg string |
| `0x0c03` | Dbg dev leave timeout |
| `0x0c06` | Dbg string params |
| `0x0c0c` | Dbg dev announce |
| `0x0c37` | Dbg ReadAttrRspCallback |
| `0x0c60` | Dbg dev remove |
| `0x0c64` | Dbg dev leave evt |
| `0x0c67` | Dbg dev Rejoin evt1 |
| `0x0c6e` | Dbg new node |
| `0x0d00` | Read info set attr |
| `0x0d01` | TOU info set attr a |
| `0x0d02` | TOU info set attr b |
| `0x0d03` | Met stat set attr |
| `0x0d04` | Format set attr |
| `0x0d05` | Hist con set attr |
| `0x0d06` | Load prof set attr |
| `0x0d07` | Supply lim set attr |
| `0x0d08` | Blk info set attr |
| `0x0d09` | Alarms set attr |
| `0x0d0a` | Metering state attr |
| `0x0d0b` | Metering report evt |
| `0x0d0c` | Metering bind request |
| `0x0d0d` | Metering report config request |
| `0x0e00` | Basic set attr |
| `0x0e01` | DC meas set attr |
| `0x0e02` | DC form set attr |
| `0x0e03` | AC meas set attr |
| `0x0e04` | AC harmonics attr |
| `0x0e05` | AC form set attr |
| `0x0e06` | AC meas a set attr |
| `0x0e07` | AC form a set attr |
| `0x0e08` | DC alarm set attr |
| `0x0e09` | AC alarm set attr |
| `0x0e0a` | AC meas b set attr |
| `0x0e0b` | AC meas c set attr |
| `0x0e0c` | Elec meas attr rep evt |
| `0x0e0d` | Elec meas bind request |
| `0x0e0e` | Elec meas report config request |
| `0x0f00` | Tunnel read attr |
| `0x0f01` | Tunnel open req |
| `0x0f02` | Tunnel open evt |
| `0x0f03` | Tunnel close req |
| `0x0f04` | Tunnel close evt |
| `0x0f05` | Tunnel trans data req |
| `0x0f06` | Tunnel trans data evt |
| `0x0f07` | Tunnel trans error req |
| `0x0f08` | Tunnel trans error evt |
| `0x1000` | IAS Zone read attr |
| `0x1001` | IAS Zone status change event |
| `0x1002` | IAS Zone enroll event |
| `0x1100` | IAS WD read attr |
| `0x1101` | IAS WD start |
| `0x1102` | IAS WD stop |
| `0x1103` | IAS WD squawk |
| `0x1200` | Kamstrup read attr |
| `0x1300` | Custom read attr |
| `0x1301` | Custom write attr |
| `0x1302` | Custom read rep config |
| `0x1303` | Custom write rep config |
| `0x1304` | Custom bind req |
| `0x1305` | Custom unbind req |
| `0x1306` | Custom bind list req |
| `0x1307` | Custom attr report |
| `0x1308` | Custom cmd report |
| `0x1309` | Custom cmd send |
| `0x1400` | Scenes basic attr |
| `0x1401` | Add scene |
| `0x1402` | View scene |
| `0x1403` | Remove scene |
| `0x1404` | Remove all scenes |
| `0x1405` | Store scene |
| `0x1406` | Recall scene |
| `0x1407` | Get scene |
| `0x1408` | Scene event |
| `0x1500` | OTA query next image event |
| `0x1501` | OTA image block event |
| `0x1502` | OTA upgrade end event |
| `0x1503` | OTA image page event |
| `0x1504` | OTA query specific file event |
| `0x1505` | OTA notify command |
| `0x1600` | WindowCovering info attr |
| `0x1601` | WindowCovering setting attr |
| `0x1606` | WindowCovering evt |
| `0x1700` | TuyaOS read basic |
| `0x1701` | TuyaOS read attr |
| `0x1702` | TuyaOS write attr |
| `0x1703` | TuyaOS sync time |
| `0x1704` | TuyaOS MCU version |
| `0x1705` | TuyaOS MCU version event |
| `0x1706` | TuyaOS event |
| `0x1707` | TuyaOS OTA notify |
| `0x1708` | TuyaOS OTA image rq |
| `0x1709` | TuyaOS OTA image |
| `0x170a` | TuyaOS OTA result |
| `0x170b` | TuyaOS PS Series on/off |
| `0x170c` | TuyaOS PS Series temp reporting |
| `0x17f0` | FuturehomeTh magic rq |
| `0x1800` | AnalogInput read basic attr |
| `0x1900` | Read Polling attr |
| `0x1901` | Set long poll interval |
| `0x1902` | Set short poll interval |
| `0x1903` | CheckIn Evt |
| `0x1a00` | Read MeterIdent attr |

Only ping, version, and the three boot events above were confirmed on the wire. The other rows are names from the adapter table; their payloads were not captured.
