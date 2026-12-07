# Hardware

The Cube-2v0-EU is a Rockchip RK3328 / Dusun DSOM-010R hub. How `flash.sh`
uses that board is [Flashing](flashing.md).

## Serial console

UART2 (TEST_UART pads on the backside of the PCB) at **1500000** 8N1 (`console=ttyS2,1500000n8`).

## Boot modes

After U-Boot is installed, function-button / `reboot ums|loader|maskrom|bootloader`
modes from the Cube boot script remain available. Maskrom recovery is
documented in
[`futurehome-cube2v0eu-boardsupport/README.md`](../futurehome-cube2v0eu-boardsupport/README.md).

## Radio connections

- The Zigbee radio is on a CP2102 USB-to-UART bridge. Look for a devicename with
`CP2102` in `/dev/serial/by-id/`. Is wired for hardware flow control, but the stock firmware doesn't use it.
- The Z-Wave radio is on UART1 (`/dev/ttyS1`), no flow control.
- The BLE radio is on UART0 (`/dev/ttyS0`), no flow control.
- UART0, UART1 and UART2 run without DMA: the board device tree deletes their
  `dmas`. With the PL330 doing RX DMA, the 8250/DW driver corrupts received
  data at each RX FIFO trigger boundary: a few bytes come back as a copy of
  earlier bytes, and the length stays right. On UART0 at 115200 baud, about a
  quarter of 134-byte frames were bad. Opening such a port logs
  `failed to request DMA`, which is expected.

## Radio services at boot

On the first boot after a full flash, `cube2v0-eu-radio-firstboot.service` runs
before this and replaces the factory radio firmware
([details](../tools/radio/README.md#automatic-flash-after-a-full-image-flash)).

`cube2v0-eu-radios.service` runs before the Supervisor. It finds out which
firmware each radio runs, and starts the host services that firmware needs.
Home Assistant lists Bluetooth adapters when it starts, so the adapter has to
be up by then. The script is `/usr/sbin/cube2v0-eu-radios`.

| Radio | Port | Firmware detected | Host service |
|---|---|---|---|
| EFR32BG22 | `/dev/ttyS0` | `hci-rcp` (Bluetooth HCI over H4) | `cube2v0-eu-hci-uart@ttyS0`: `btattach ... -N`, then BlueZ |
| EFR32BG22 | | `bgapi-ncp`, `gecko-bgapi-dfu` | none |
| EFR32MG12 | CP2102N (`/dev/serial/by-id/...CP2102N...`) | `ezsp`, `spinel` | none: ZHA, Zigbee2MQTT and the OpenThread Border Router open the port themselves |
| ZGM130S | `/dev/ttyS1` | `zwave-serialapi` | none: Z-Wave JS opens the port itself |

How it works:
- Each radio's probes are safe for every firmware that may be on it, and run
  in the same order as `tools/radio/cube_radio.py`.
- A port that another process holds is not probed.
- The results are in `/run/cube2v0-eu/radios`; `cube2v0-eu-radios status`
  prints them.

To add a firmware, add a probe to that radio's `detect_*` function and an
`action_<radio>_<firmware>` function that starts its service.

Optional settings go in `/mnt/data/cube2v0-eu/radios.conf`:
- `RADIOS_SKIP="zgm130s"` never probes the listed radios, for example while
  working on one.
- `BG22_HCI_BAUD=115200` sets the baud rate of the HCI RCP.

**Before reflashing a radio,** stop its service so the port is free, for example
`systemctl stop cube2v0-eu-hci-uart@ttyS0`. Afterwards, run
`systemctl restart cube2v0-eu-radios`.

## Radio DT overlays

The image powers the three onboard radios. U-Boot reads `overlays=` from
`haos-config.txt` on the boot partition and applies those `.dtbo` files before
starting the kernel. The image default, copied from `boot-env.txt` at build
time, is:

```text
overlays=rockchip-cube-2v0-eu-efr32mg12-power-on rockchip-cube-2v0-eu-efr32bg22-power-on rockchip-cube-2v0-eu-zgm130s-power-on
```

The base device tree still leaves each radio unpowered, so deleting a name from
that line keeps the matching radio off. A `*-power-manualcontrol` overlay
disables that radio's regulator node so userspace can drive the power GPIO;
use it instead of the matching `*-power-on` overlay.
