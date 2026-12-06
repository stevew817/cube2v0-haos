# cube2v0-haos

A custom build of Home Assistant OS for the **Futurehome Cube-2v0-EU**. This
project is neither supported by or affiliated with Futurehome or Home Assistant.

Prebuilt images can be found on the [releases page](https://github.com/stevew817/cube2v0-haos/releases).

Under-the-hood documentation, e.g. for building an image, publishing a release,
and board details are under [`docs/`](docs/README.md).

## What you need

- The Cube and a USB-C cable that carries data
- A USB pendrive (preferably >= 32GB) to store the Home Assistant apps and data
- A Linux or macOS computer
- [`rkdeveloptool`](https://github.com/rockchip-linux/rkdeveloptool) on your `PATH`
- `xz`, to unpack the release
- `python3`, used while backing up and restoring
- This repository, for `flash.sh`. Building an image from source is separate;
  see [Building](docs/building.md)

## Get the flashing tools

```bash
git clone https://github.com/stevew817/cube2v0-haos.git
cd cube2v0-haos
```

## Download a release

From the [releases page](https://github.com/stevew817/cube2v0-haos/releases),
download the disk image:

```text
haos_cube2v0-eu-<version>.img.xz
```

The matching `.raucb` on that release is the update bundle Home Assistant OS
installs after the hub is running.

Leave a few gigabytes free next to the download. The script unpacks the compressed
`.img` beside the archive.

## Put the Cube in loader mode

Power the hub off. Hold the function button while connecting USB-C. The U-Boot
already on the hub starts in loader mode and shows up as a Rockchip USB device.

```bash
rkdeveloptool ld
```

The listing should show one device, in Loader mode. Disconnect any other
Rockchip board first; the flasher script stops when more than one is attached.

## Back up the eMMC

Take a backup of the original flash content if you think you might need to
restore it later.

```bash
./flash.sh backup -o /path/to/backup_folder
```

This reads the entire eMMC into the requested folder. U-Boot as shipped on these
hubs has an issue where it can only return the first 32 MiB (of 8GiB).
The backup script can detect this condition, and can (and will) patch the broken
loader in eMMC, and then stop (because the copy still running in memory is the
old one). When asked by the script, hold the function button, reconnect USB-C,
and run the same command again.

## Flash the HAOS image

```bash
./flash.sh flash -i /path/to/haos_cube2v0-eu-<version>.img.xz
```

`flash` unpacks the archive and writes that disk image from the start of the
eMMC. It asks before overwriting. Pass `--yes` to skip the question. The Cube
reboots when the write finishes.

Flashing replaces the installed system. To put a backup back:

```bash
./flash.sh restore /path/to/backup_folder
```

`restore` writes the regions recorded in that directory's
`partition-table.json`, and it asks before overwriting.

`--dry-run` on either command prints what it would write and leaves the eMMC
alone.

## After it boots

The hub starts Home Assistant OS. Later OS updates are offered in Home
Assistant and come from this repository's releases. An OS update needs a
reboot and leaves the data partition in place. Core, Supervisor, and add-ons
still update from Home Assistant's own channels.

After first boot, when connected to ethernet, it will announce itself on the
network using `homeassistant` as hostname. If you want to find it, try going to
`homeassistant.local` (assuming mDNS is enabled on your network).

After going through initial setup, insert the USB pendrive into the hub and go
to settings -> storage, and tell it to move the data partition onto the drive.
If you don't do this, then it will be impossible to install Zigbee or Z-Wave
support since the built-in 8GB eMMC is too small to load extra apps.

### Radio firmware
The hub ships with firmware on its Zigbee and Bluetooth radios that Home
Assistant can't use. On the first boot after `flash.sh flash`, the hub replaces
both: an EZSP NCP on the EFR32MG12 (Zigbee), and a Bluetooth HCI controller on
the EFR32BG22. Before that, it backs up the Zigbee and Z-Wave radios' stored
networks. Together that takes about five minutes. Don't unplug the hub during it; if
power does fail, the next boot tries again.

- It only replaces the factory firmware. A chip that already runs something else
  keeps it, along with its network.
- OS updates never do this. A hub that got this feature through an OS update can
  be [flashed by hand](tools/radio/README.md).
- The Zigbee network that the Futurehome software stored on the chip is erased,
  after it has been backed up. If the backup fails on five boots in a row, the
  Zigbee radio is flashed without one.
- The Z-Wave radio keeps its firmware and its network.
- The backups are in `/mnt/overlay/cube2v0-eu/radio-backup/` on the hub. OS
  updates leave them alone, but a device wipe or another `flash.sh flash` deletes
  them, and Home Assistant's own backups don't include them. Copy them off the
  hub, and keep them private: they hold the networks' keys. See
  [NVM backups](tools/radio/README.md#nvm-backups).
- `flash.sh backup` doesn't cover the radio chips. The factory Bluetooth firmware
  can't be put back, but the Futurehome software never used it. The Zigbee
  firmware can, with the image from your own backup. Do that with the radio
  tools before `flash.sh restore`, while the hub still runs Home Assistant OS.

### Bluetooth support
Home Assistant should discover the Bluetooth adapter by itself.

### Z-Wave support
When configuring Z-Wave, tell it the Z-Wave radio is on `/dev/ttyS1`.

### Zigbee support
The EFR32MG12 runs an EZSP NCP firmware (see [Radio firmware](#radio-firmware)).
Configure the integration:
- **ZHA:** radio type EZSP, port
  `/dev/serial/by-id/<some-string-containing-CP2102N>`, 115200 baud, hardware
  flow control.
- **Zigbee2MQTT:** `adapter: ember`, `baudrate: 115200`, `rtscts: true`.
