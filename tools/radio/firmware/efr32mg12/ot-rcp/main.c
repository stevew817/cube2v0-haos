// Entry point of the Cube-2v0-EU OpenThread RCP: the usual Silicon Labs
// superloop, plus the escape hatch check before anything else.

#include "sl_component_catalog.h"
#include "sl_system_init.h"
#include "sl_system_process_action.h"
#if defined(SL_CATALOG_POWER_MANAGER_PRESENT)
#include "sl_power_manager.h"
#endif

#include "cube_escape_hatch.h"

void app_init(void);
void app_process_action(void);

int main(void)
{
  // First of all, before any initialisation that could hang: reboot into the
  // bootloader if the host holds PA4 low (see cube_escape_hatch.c).
  cube_escape_hatch_check();

  sl_system_init();
  app_init();

  while (1) {
    sl_system_process_action();
    app_process_action();
#if defined(SL_CATALOG_POWER_MANAGER_PRESENT)
    sl_power_manager_sleep();
#endif
  }
}
