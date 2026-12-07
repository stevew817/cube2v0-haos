# Cube Radios

Switches the Cube's radios between the firmwares included in the OS image.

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

The app can be stopped when you're done.

It has access to the host's D-Bus, which amounts to full control of the hub.
