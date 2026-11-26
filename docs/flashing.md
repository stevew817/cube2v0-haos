# Flashing

`flash.sh` backs up, writes, and restores the Cube-2v0-EU eMMC over USB.

Hold the function button while connecting USB-C. The U-Boot already installed
on the Cube enumerates in Loader mode, and `./flash.sh` uses `rkdeveloptool`
against that U-Boot. Serial console and the other boot modes are in
[Hardware](hardware.md).

U-Boot on hubs with original firmware can only read the first 32 MiB (reads past
that return `0xCC`). `./flash.sh backup` detects this condition, patches the
uboot partition, and stops. Enter loader mode again (disconnect and reconnect
the USB-C cable while holding the button) and rerun the backup operation to
actually back up the whole 8GB.

Maskrom mode is the case where that factory U-Boot is not running. `./flash.sh`
then builds and downloads the usbplug loader from `futurehome-cube2v0eu-boardsupport`.
Recovery for that case is documented in
[`futurehome-cube2v0eu-boardsupport/README.md`](../futurehome-cube2v0eu-boardsupport/README.md).

```bash
./flash.sh backup -o cube-backup   # save the current eMMC
./flash.sh flash -i IMAGE.img.xz   # write a disk image
./flash.sh restore cube-backup     # write a backup back
```

With no `-i` / `--image`, `flash` uses the newest `output/*.img.xz` from a local build.

`flash` unpacks the `.img.xz` and writes that disk image from LBA 0. `backup`
runs `scripts/backup-emmc-partitions.sh` and forwards every argument after the
command. `restore` writes the `wl` steps recorded in that backup's
`partition-table.json`. `flash` and `restore` ask before overwriting the eMMC.

`./flash.sh` with no command, or `-h` / `--help` on `flash` and `restore`,
prints the command summary. `./flash.sh backup -h` prints the backup script's
own help, because those arguments are forwarded.

## `backup`

| Option | Meaning |
|--------|---------|
| `-o DIR` | Directory for the images. Default: `./emmc-backup-YYYYMMDD-HHMMSS`. A later run with the same directory resumes: an image that already has the expected size is left in place. |
| `--list-only` | Print the partition table and skip the partition images. If the 32 MiB read bug is present, the script stops and tells you to re-run without this flag so it can patch U-Boot. |
| `--rebuild` | Rebuild the Maskrom usbplug loader with the board-support makefile. |
| `--loader FILE` | Usbplug binary to download in Maskrom mode, in place of the board-support output. |
| `--bsp DIR` | Board-support directory for that loader. Default: `futurehome-cube2v0eu-boardsupport/` in this repository. |
| `-h`, `--help` | Show `backup-emmc-partitions.sh` help. |

`--rebuild`, `--loader`, and `--bsp` matter when the Cube is in Maskrom mode.
Loader mode uses the U-Boot already running on the hub.

## `flash`

| Option | Meaning |
|--------|---------|
| `-i`, `--image FILE` | Disk image (`.img.xz` or `.img`). A positional path means the same thing. Default: newest `output/*.img.xz`. |
| `-y`, `--yes` | Overwrite the eMMC without asking. With no terminal, the write is refused unless this flag is set. |
| `--no-reset` | Leave the device in Loader mode after the write. |
| `--dry-run` | Resolve the image and print the `rkdeveloptool` steps. The eMMC is left unchanged. |
| `--rebuild` | Rebuild the Maskrom usbplug loader. |
| `--loader FILE` | Usbplug binary to download in Maskrom mode. |
| `--bsp DIR` | Board-support directory for that loader. Default: `futurehome-cube2v0eu-boardsupport/`. |
| `-h`, `--help` | Show `flash.sh` help. |

`--force` is a `restore` option. `flash` exits if it is passed.

## `restore`

| Option | Meaning |
|--------|---------|
| `DIR` | Backup directory. `--from DIR` means the same thing. Default: the newest among `backup/partition-table.json`, `emmc-backup-*/partition-table.json` in the repository, and `emmc-backup-*/partition-table.json` in the current directory. |
| `--force` | Write a backup whose `partition-table.json` is marked incomplete. |
| `-y`, `--yes` | Overwrite the eMMC without asking. |
| `--no-reset` | Leave the device in Loader mode after the write. |
| `--dry-run` | Print the restore steps. The eMMC is left unchanged. |
| `--rebuild` | Rebuild the Maskrom usbplug loader. |
| `--loader FILE` | Usbplug binary to download in Maskrom mode. |
| `--bsp DIR` | Board-support directory for that loader. Default: `futurehome-cube2v0eu-boardsupport/`. |
| `-h`, `--help` | Show `flash.sh` help. |

`--image` is a `flash` option. `restore` exits if it is passed.
