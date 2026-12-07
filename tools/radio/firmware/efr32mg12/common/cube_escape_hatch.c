// Escape hatch into the bootloader that does not depend on EZSP, on the
// UART, or on any of the SDK's initialisation.
//
// On the Cube-2v0-EU the module's PA4 is wired to the host SoC's GPIO1_A3,
// and nothing else is on the line (docs/ai/original-radio-fw.md, "Bootloader
// entry pins"). With GPIO1_A3 released, PA4 follows this chip's own pull, so
// with the pull-up below it reads high unless the host drives it low.
//
// To use it: drive GPIO1_A3 low, pulse nRESET, keep GPIO1_A3 low for about
// 2 s, release it, then talk to the Futurehome bootloader (ping answers 0x98).
//
// main() calls this before sl_system_init(). The first NCP image ran it after
// sl_system_init(), hung inside it, and could only be recovered over SWD
// (docs/ai/updating-to-zigbee-EZSP-NCP.md, "Leftover NVM3 data"). So this runs on
// the reset clock (HFRCO, 19 MHz) and uses nothing but the GPIO registers and
// the core's cycle counter, which need no set-up.
//
// PA4 is used for nothing else, so the UART and its RTS/CTS flow control are
// left alone. The pin is pulled up only for the check; afterwards it, the GPIO
// clock and the cycle counter are put back as they were. The reboot uses
// bootloader_rebootAndInstall(), which only writes the standard Gecko reset
// cause (0xF00F0202 at 0x20000000) and resets; the on-chip Gecko bootloader
// 1.7.0 honours it.

#include "cube_escape_hatch.h"

#include <stdbool.h>
#include <stdint.h>

#include "em_device.h"
#include "em_gpio.h"
#include "btl_interface.h"

#define CUBE_ESCAPE_HATCH_PORT       gpioPortA
#define CUBE_ESCAPE_HATCH_PIN        4
#define CUBE_ESCAPE_HATCH_SETTLE_US  2000   // pull-up charging the line
#define CUBE_ESCAPE_HATCH_HOLD_US    50000  // PA4 must stay low this long

// Cycles per microsecond. SystemCoreClock is set by SystemInit() before main()
// (19 MHz HFRCO out of reset); round up so the waits are never shorter.
static uint32_t cycles_per_us(void)
{
  return (SystemCoreClock + 999999u) / 1000000u;
}

static bool pa4_low(void)
{
  return GPIO_PinInGet(CUBE_ESCAPE_HATCH_PORT, CUBE_ESCAPE_HATCH_PIN) == 0;
}

// Wait `us` microseconds. With `while_low`, stop early (returning false) as
// soon as PA4 reads high.
static bool wait_us(uint32_t us, bool while_low)
{
  uint32_t start = DWT->CYCCNT;
  uint32_t cycles = us * cycles_per_us();
  while (DWT->CYCCNT - start < cycles) {
    if (while_low && !pa4_low()) {
      return false;
    }
  }
  return true;
}

void cube_escape_hatch_check(void)
{
  // Save what is changed, to put it back afterwards.
  uint32_t demcr = CoreDebug->DEMCR;
  uint32_t dwt_ctrl = DWT->CTRL;
  uint32_t busclk = CMU->HFBUSCLKEN0;

  CoreDebug->DEMCR = demcr | CoreDebug_DEMCR_TRCENA_Msk;
  DWT->CTRL = dwt_ctrl | DWT_CTRL_CYCCNTENA_Msk;
  CMU->HFBUSCLKEN0 = busclk | CMU_HFBUSCLKEN0_GPIO;

  GPIO_PinModeSet(CUBE_ESCAPE_HATCH_PORT, CUBE_ESCAPE_HATCH_PIN, gpioModeInputPull, 1);
  wait_us(CUBE_ESCAPE_HATCH_SETTLE_US, false);

  // Normal boot: PA4 high, so this returns at once. Otherwise PA4 has to stay
  // low for the whole hold time, so a glitch cannot trigger it.
  bool held = pa4_low() && wait_us(CUBE_ESCAPE_HATCH_HOLD_US, true);

  GPIO_PinModeSet(CUBE_ESCAPE_HATCH_PORT, CUBE_ESCAPE_HATCH_PIN, gpioModeDisabled, 0);
  if (held) {
    bootloader_rebootAndInstall();
  }

  CMU->HFBUSCLKEN0 = busclk;
  DWT->CTRL = dwt_ctrl;
  CoreDebug->DEMCR = demcr;
}
