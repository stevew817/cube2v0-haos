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
