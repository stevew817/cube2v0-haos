# Switching the EFR32MG12 to an OpenThread RCP

With an OpenThread RCP on the EFR32MG12, Home Assistant's OpenThread Border Router add-on can run a Thread network on the hub's own radio. Matter-over-Thread devices need that border router. Home Assistant's Matter integration is then the Matter controller. The hub can't bridge Zigbee devices into Matter this way.

The RCP replaces the Zigbee firmware: the chip runs the stock coordinator, the EZSP NCP or the RCP, one at a time.

The bootloader, its requirements on an image, and leftover NVM3 data are the same as for the NCP; see [updating-to-zigbee-EZSP-NCP.md](updating-to-zigbee-EZSP-NCP.md). How the RCP is built and configured is in the [chip README](../../tools/radio/firmware/efr32mg12/README.md#ot-rcp).

## The image

| Image | Where it comes from | Use |
|---|---|---|
| `cube-ot-rcp.gbl` | `tools/radio/firmware/build.sh efr32mg12/ot-rcp` | Going to the RCP from stock or any other firmware. It erases NVM3 first. |
| `cube-ot-rcp-keep-nvm3.gbl` | Same build | Not needed in practice: the RCP keeps no network data on the chip. The Thread network lives in the add-on. |

The RCP talks Spinel over USART0 at 460800 baud with RTS/CTS, on the same pins as the NCP.

## Getting into the bootloader

| Firmware on the chip | Way in |
|---|---|
| Our RCP | Spinel `RESET` (`0x01`) with type `SPINEL_RESET_BOOTLOADER` (3). The RCP answers with `bootloader_rebootAndInstall()`. |
| Our RCP, hung or silent | The PA4 escape hatch, as for the NCP |

`cube_radio.py` sends the Spinel request when neither the stock firmware nor an EZSP NCP answers. It first reads a Spinel property at 460800 baud, then at 115200, and sends the reset at the speed that answered. Then it goes back to 115200 to talk to the bootloader.

In Gecko SDK 4.4.6 the Spinel bootloader reset is compiled out even with the `bootloader_interface` component present, because of an include missing from the SDK's OpenThread config header. The RCP turns it on explicitly. The chip README has the details.

## Switching

Stop the OpenThread Border Router add-on, ZHA or Zigbee2MQTT first, so the port is free.

| From → to | Command |
|---|---|
| Stock or NCP → RCP | `cube_radio.py flash efr32mg12 cube-ot-rcp.gbl` |
| RCP → NCP | `cube_radio.py flash efr32mg12 cube-ezsp-ncp.gbl` |
| RCP → stock | `cube_radio.py flash efr32mg12 gecko_ncp.gbl` |

Switching away from Zigbee loses the Zigbee network stored on the chip. Back it up from ZHA or Zigbee2MQTT first.

## Configuring the add-on

In the OpenThread Border Router add-on:
- device: `/dev/serial/by-id/<some-string-containing-CP2102N>`;
- baud rate: 460800;
- hardware flow control: on.

## Tested on the hub

| Step | Result |
|---|---|
| EZSP NCP → RCP (NVM3-erasing GBL), entered through EZSP | Flashed in 36 s. `detect` reports Spinel 4.3 at 460800 baud, `SL-OPENTHREAD/2.4.6.0_GitHub-bdb394eb3`. |
| RCP → bootloader through Spinel `RESET` | Ping `0x98` |
| nRESET, then RCP → bootloader through the escape hatch | The RCP answered Spinel after the reset; after the hatch, ping `0x98` |
| nRESET from the bootloader | The RCP starts again |
| Spinel `PHY_TX_POWER` after a reset, then set to 10, 13, 16 and 20 dBm | Reads 10 (the default), then 10, 13, 15 and 20. The PA runs on 3.3 V (measured), so these values match the hardware. |
| Stock (peek/poke build) → RCP | Flashed, and the RCP starts. The GBL erased the stock NVM3 data first. |
| The add-on's own `otbr-agent` (add-on 3.5.0, stable and beta builds) in a throwaway container | Both accept the RCP: no API version error, `rcp version` and `txpower` (10 dBm) answer, and `scan` finds Thread networks nearby. |

Checked offline as well:
- the RCP's Spinel API versions fit the add-on's host: the RCP is at API 11 and needs a host at 4 or newer; the add-on's OpenThread (both builds) is at 12 and accepts RCPs from 4;
- `main()` calls the escape hatch before `sl_system_init()`;
- the generated UART configuration has the board's pins, 460800 baud and hardware flow control;
- the GBL has only tags the bootloader knows, and an NVM3 erase.

Not tested yet: the add-on installed through Home Assistant, a Thread network with real devices, and real RF range at any power.

## TX power

The default is 10 dBm. The host can set anything up to about +19 dBm over Spinel, for example `ot-ctl txpower 13` once the add-on runs. A value set that way is lost when the RCP resets; to keep it, change `OPENTHREAD_CONFIG_DEFAULT_TRANSMIT_POWER` in the `.slcp`. In the EU, 2.4 GHz is limited to 20 dBm EIRP including antenna gain, so stay below 20 dBm conducted.
