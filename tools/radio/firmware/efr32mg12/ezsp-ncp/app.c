// Application hooks of the Cube-2v0-EU EZSP NCP. Nothing beyond what the
// ncp-uart-hw sample does; the XNCP commands are in cube_xncp.c.

#include PLATFORM_HEADER
#include "ember.h"

void app_init(void)
{
}

void app_process_action(void)
{
}

void emberAfRadioNeedsCalibratingCallback(void)
{
  sl_mac_calibrate_current_channel();
}

void emberAfMainInitCallback(void)
{
}
