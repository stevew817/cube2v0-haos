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
| Public address | `4C:5B:B3:08:12:EB` |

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

## Zigbee

EFR32MG12 behind the CP2102N (`10c4:ea60`). Open the port from `/dev/serial/by-id/` rather than `ttyUSB0` or `ttyUSB1`: those two swap across boot, and the CH340 on the other USB serial port is the CFG UART, not this radio.

The coordinator firmware on the chip speaks the framed protocol below. EZSP/ASH frames get no response.

| Item | Value |
|------|--------|
| Port settings | 115200 8N1 |
| Flow control | Host RTS must be asserted for the whole session |
| Firmware | 1.15.3 |
| Ping status | `0x04` (ready) |

RTS is the coordinator's CTS. Assert it with `TIOCM_RTS` and leave termios `CRTSCTS` off. The CP2102 CTS bit reads clear the whole time, including while the coordinator is transmitting. With `CRTSCTS` set, the kernel accepts the write and never shifts it out.

`nRESET` is GPIO1_A0, active low, pulled up on the module. Leave it released (input / pull none) except for a short low pulse. Pulse it only while RTS is already asserted if a boot trace is needed. Boot on the unit that was read emitted, in order, SoC booted (`0x0005`, payload `00`), a debug string (`0x0c06`, length-prefixed `nvmDevBitmask`), and Network ready (`0x0107`, payload `00`).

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
| `0x98` | Second status the adapter accepts, on a return path of its own. |
| other | Unknown to the adapter. |
| empty | No status byte. |

Version payload on a successful read is 9 bytes. Byte 0 is `0x00`. Bytes 3, 4 and 5 are the firmware major, minor and patch. On the hub that was read the payload was `00 02 04 01 0f 03 06 09 02`, so the firmware is 1.15.3. The same layout in an older adapter log (`00 02 04 01 08 0d 06 09 02`) was reported as 1.8.13. Bytes 1–2 (`02 04`) and bytes 6–8 (`06 09 02`) were the same in both reports. The adapter copies bytes 1 through 8 into consecutive fields and only treats bytes 3–5 as the firmware triplet it compares with its `fw_version` file.

Sending a request with kind `000` (HDR without `0x20`) still gets a response, but the status byte is `0x85` and the version payload is not returned.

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
