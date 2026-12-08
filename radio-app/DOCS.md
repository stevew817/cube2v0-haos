# Cube Radios

Switches the Cube's radios between the firmwares included in the OS image, and
downloads the radios' backups.

## Switching firmware

1. Make a backup of your Zigbee network in ZHA or Zigbee2MQTT if you want to
   keep it.
2. Stop whatever uses the radio: disable the ZHA integration, or stop
   Zigbee2MQTT or the OpenThread Border Router app.
3. Start this app, open its page, and choose **Switch**. Writing takes about a
   minute. Don't unplug the hub meanwhile.
4. Set up the integration for the new firmware, with the settings on the page.

**Switch** erases the network stored on the radio. **Update** writes the version
that came with this OS release and keeps the network.

If writing fails, try again: the radio stays in its bootloader and can still be
written to.

If the page says a radio still runs the factory firmware, switch it to the one you
want. That happens if the hub was upgraded from an OS version that didn't replace
it, or if that failed. The factory Zigbee network is backed up first.

## Backups

The files on this page hold your networks' keys. Keep them private.

| Radio | What to do |
|---|---|
| Zigbee | Back up and restore in ZHA or Zigbee2MQTT. The file here is the factory network, saved before the first boot replaced the factory firmware. |
| Thread | The radio stores no network. It lives in Home Assistant and the OpenThread Border Router app, so include that app in your Home Assistant backups. |
| Bluetooth | The radio stores no pairings. The hub's operating system keeps them. They aren't in Home Assistant's backups: after a full reflash, pair again. |
| Z-Wave | Use Z-Wave JS: the Z-Wave integration can download and restore a backup. The first-boot backup is here too, and **Back up now** makes a new one while Z-Wave JS is stopped. |

### Restoring a Z-Wave backup

**Use Z-Wave JS**, also for the files from this page. It converts a file before
writing it, so it takes backups that this app refuses.

**Restore without Z-Wave JS** on the app's page is a last resort:

- Losing power or restarting the hub during the restore can break the Z-Wave radio
  for good. It can't be repaired.
- Many backups are refused, because they aren't safe to write back unconverted.
- If it fails, keep the hub powered, leave Z-Wave JS stopped, and try again.

What was on the radio is saved first, as a new backup on the page.

## Going back to the factory Zigbee firmware

Only useful before you put the Futurehome software back with `flash.sh restore`.
Home Assistant can't use this firmware.

The firmware can't be downloaded anywhere, and isn't included here. It is in the
eMMC backup you made with `flash.sh backup` before installing Home Assistant OS:

1. On a Linux computer, take it out of the backup:

   ```bash
   debugfs -R "dump /var/lib/futurehome/zigbee-ad/firmware/gecko_ncp.gbl gecko_ncp.gbl" BACKUP_FOLDER/*-rootfs.img
   ```

   On a Mac, run `brew install e2fsprogs` first, and use
   `$(brew --prefix e2fsprogs)/sbin/debugfs`.
2. On the app's page, open **Go back to the factory Zigbee firmware** and choose
   `gecko_ncp.gbl`. Only version 1.15.3 is accepted.
3. Choose the factory network: the backup on the hub, or an `efr32mg12-nvm3.bin`
   you downloaded earlier.

## Good to know

The app can be stopped when you're done.

It has access to the host's D-Bus, which amounts to full control of the hub.
