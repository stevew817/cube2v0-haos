# Documentation

For the end-user guide to flashing a released image onto a Cube-2v0-EU, see the [repository README](../README.md).

Under this folder resides the technical documentation.

| Page | What it covers |
|------|----------------|
| [Building](building.md) | Local image builds, `build.sh` flags, repository layout |
| [Flashing](flashing.md) | What `flash.sh` reads and writes on the eMMC |
| [Releasing](releasing.md) | RAUC signing, GitHub releases, OTA channel files, upstream bumps |
| [Hardware](hardware.md) | Serial console, boot modes, radio overlays |
| [Radio firmware tools](../tools/radio/README.md) | Identifying and flashing the firmware on the three radio chips |
| [Investigating a radio's firmware](ai/radio-fw-investigation-method.md) | How the MG12's stock firmware and DFU path were worked out safely; the method for the BG22 and ZGM130S |
| [Stock radio firmware](ai/original-radio-fw.md) | Protocols, bootloaders and update paths of the stock radio firmware |
| [Switching the EFR32MG12 to an EZSP NCP](ai/updating-to-zigbee-EZSP-NCP.md) | Crossflashing between stock and the EZSP NCP: images, bootloader entry, NVM3, requirements for other firmware, what was tested |
| [Switching the EFR32MG12 to an OpenThread RCP](ai/updating-to-thread-RCP.md) | The Thread RCP for the OpenThread Border Router add-on: image, bootloader entry over Spinel, switching, what was tested |
| [Switching the EFR32BG22 to an HCI RCP](ai/updating-to-bluetooth-HCI.md) | Plan for BlueZ: what the BG22's bootloader accepts, ways back into it, the escape hatch, and the decisions still open |
| [Recovering the EFR32MG12 over SWD](ai/mg12-swd-recovery.md) | Wiring, backup, finding where firmware hangs, and writing stock 1.15.3 back with a probe |
