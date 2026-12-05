// Escape hatch into the Gecko bootloader that does not depend on HCI, on the
// UART driver, or on any of the SDK's initialisation. Same check as the
// inspector (../inspector/inspector.c), which was proven on a hub.
//
// On the Cube-2v0-EU the module's PA06 is the USART0 RX line, driven by the
// host's UART0 TX. The host holds a UART break (TX low) across an nRESET
// pulse; at start-up PA06 then reads low. In normal operation the line idles
// high, and a 50 ms low never happens before the UART is even set up.
//
// main() calls this before sl_system_init(), so it runs on the reset clock
// (HFRCODPLL, 19 MHz) and touches only the GPIO clock and PA06's mode, which
// it puts back. The waits are bounded loops: the DWT cycle counter may not
// run in secure state on a debug-locked part, which would hang a wait on it.
// The reboot writes the standard Gecko reset cause (BOOTLOAD, 0xF00F0202 at
// 0x20000000) and resets, as bootloader_rebootAndInstall() does.

#include "cube_escape_hatch.h"

#include <stdbool.h>
#include <stdint.h>

#include "em_device.h"
#include "btl_reset_info.h"

#define HATCH_PORT          0u      // gpioPortA
#define HATCH_PIN           6u      // PA06, USART0 RX
#define HATCH_SETTLE_MS     2u      // pull-up charging the line
#define HATCH_HOLD_MS       50u     // PA06 must stay low this long
// Loop iterations per millisecond at 19 MHz: each iteration is a volatile
// GPIO read and a few instructions, well over 1 cycle, so this overestimates
// the wait rather than shortening it.
#define HATCH_LOOPS_PER_MS  40000u

static bool pa06_low(void)
{
  return ((GPIO->P[HATCH_PORT].DIN >> HATCH_PIN) & 1u) == 0u;
}

static bool hatch_wait(uint32_t ms, bool while_low)
{
  for (uint32_t n = ms * HATCH_LOOPS_PER_MS; n; n--) {
    bool low = pa06_low();
    if (while_low && !low) {
      return false;
    }
  }
  return true;
}

__attribute__((noreturn)) static void reboot_into_bootloader(void)
{
  volatile uint32_t *cause = (volatile uint32_t *)SRAM_BASE;
  *cause = ((uint32_t)BOOTLOADER_RESET_SIGNATURE_VALID << 16) | BOOTLOADER_RESET_REASON_BOOTLOAD;
  __DSB();
  NVIC_SystemReset();
}

void cube_escape_hatch_check(void)
{
  uint32_t clken0 = CMU->CLKEN0;
  uint32_t model = GPIO->P[HATCH_PORT].MODEL;
  uint32_t dout = GPIO->P[HATCH_PORT].DOUT;

  CMU->CLKEN0 = clken0 | CMU_CLKEN0_GPIO;

  GPIO->P[HATCH_PORT].DOUT = dout | (1u << HATCH_PIN);  // pull-up
  GPIO->P[HATCH_PORT].MODEL = (model & ~_GPIO_P_MODEL_MODE6_MASK)
                              | (_GPIO_P_MODEL_MODE6_INPUTPULL << _GPIO_P_MODEL_MODE6_SHIFT);
  hatch_wait(HATCH_SETTLE_MS, false);
  bool held = pa06_low() && hatch_wait(HATCH_HOLD_MS, true);

  GPIO->P[HATCH_PORT].MODEL = model;
  GPIO->P[HATCH_PORT].DOUT = dout;
  if (held) {
    reboot_into_bootloader();
  }
  CMU->CLKEN0 = clken0;
}
