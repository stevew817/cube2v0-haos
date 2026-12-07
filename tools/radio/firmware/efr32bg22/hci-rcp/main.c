// Cube-2v0-EU Bluetooth HCI RCP: Gecko SDK bt_rcp's main loop, plus the
// escape hatch check before anything else (cube_escape_hatch.c).

#include "sl_component_catalog.h"
#include "sl_system_init.h"
#include "sl_system_process_action.h"
#if defined(SL_CATALOG_POWER_MANAGER_PRESENT)
#include "sl_power_manager.h"
#endif

#include "cube_escape_hatch.h"

int main(void)
{
  // Before the SDK touches clocks, the radio or the UART: reboot into the
  // bootloader if the host holds a UART break (PA06 low).
  cube_escape_hatch_check();

  sl_system_init();

  while (1) {
    sl_system_process_action();
#if defined(SL_CATALOG_POWER_MANAGER_PRESENT)
    sl_power_manager_sleep();
#endif
  }
}
