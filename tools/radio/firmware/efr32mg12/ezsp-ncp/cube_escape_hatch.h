#ifndef CUBE_ESCAPE_HATCH_H
#define CUBE_ESCAPE_HATCH_H

// Reboots into the bootloader if the host holds PA4 low at start-up.
// Returns otherwise, after about 2 ms. Needs no initialisation: call it
// first thing in main(), before sl_system_init().
void cube_escape_hatch_check(void);

#endif
