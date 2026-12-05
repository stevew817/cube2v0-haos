#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Halt an EFR32 Series 1 core right after reset, through a CMSIS-DAP probe.

For firmware that resets in a loop, or otherwise drops the debug connection
as soon as it runs. OpenOCD's "connect under reset" cannot finish on these
chips: while nRESET is held, the system power domain never acknowledges
CSYSPWRUPREQ, so every memory access through the AHB-AP answers WAIT. This
script holds nRESET, switches the probe to SWD, requests debug and system
power-up, releases nRESET, and writes DHCSR to halt the core straight away.
The chip runs its bootloader stages first, which leaves milliseconds for the
halt to land before the application starts.

Afterwards the core stays halted, and any tool can attach without a reset:
    pyocd commander -t cortex_m -O connect_mode=attach -O resume_on_disconnect=false
or OpenOCD with target/efm32.cfg and no reset_config.

It needs pyOCD (pip install pyocd), the probe's nRESET wired to the module,
and nothing else; it does not touch flash.

    python3 swd_halt_after_reset.py [--clock HZ]

AI-assisted: written with Claude Code.
"""
import argparse
import time

from pyocd.core.session import Session
from pyocd.probe.aggregator import DebugProbeAggregator
from pyocd.probe.debug_probe import DebugProbe

DP_ABORT, DP_CTRL_STAT, DP_SELECT = 0x0, 0x4, 0x8
AP_CSW, AP_TAR, AP_DRW = 0x00, 0x04, 0x0C
DHCSR = 0xE000EDF0
DHCSR_HALT = 0xA05F0003      # DBGKEY | C_HALT | C_DEBUGEN
DHCSR_S_HALT = 1 << 17
CSW_32BIT = 0x23000002       # 32-bit, no auto-increment, default HPROT
POWERUP_REQ = 0x50000000     # CSYSPWRUPREQ | CDBGPWRUPREQ
POWERUP_ACK = 0xA0000000     # CSYSPWRUPACK | CDBGPWRUPACK


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--clock", type=int, default=1_000_000, help="SWD clock in Hz")
    args = ap.parse_args()

    probes = DebugProbeAggregator.get_all_connected_probes()
    if not probes:
        raise SystemExit("no debug probe found")
    probe = probes[0]
    Session(probe, target_override="cortex_m")  # pyOCD wants one; it is never opened
    probe.open()
    try:
        probe.connect(DebugProbe.Protocol.SWD)
        probe.set_clock(args.clock)

        probe.assert_reset(True)
        time.sleep(0.05)
        # JTAG-to-SWD switch with line resets, then idle cycles.
        probe.swj_sequence(51, (1 << 51) - 1)
        probe.swj_sequence(16, 0xE79E)
        probe.swj_sequence(51, (1 << 51) - 1)
        probe.swj_sequence(8, 0)
        dpidr = probe.read_dp(0x0)
        print(f"DPIDR {dpidr:#010x} (nRESET held)")
        probe.write_dp(DP_ABORT, 0x1E)  # clear sticky errors
        probe.write_dp(DP_CTRL_STAT, POWERUP_REQ)
        probe.write_dp(DP_SELECT, 0)    # AP0, bank 0
        probe.flush()

        probe.assert_reset(False)
        # The system domain comes up a moment after nRESET is released; AP
        # accesses before its power-up ack are lost.
        deadline = time.monotonic() + 1.0
        while True:
            ctrl = probe.read_dp(DP_CTRL_STAT)
            if ctrl & POWERUP_ACK == POWERUP_ACK:
                break
            if time.monotonic() > deadline:
                raise SystemExit(f"no power-up ack after reset: CTRL/STAT {ctrl:#010x}")

        dhcsr, last = None, None
        for attempt in range(1, 51):
            try:
                probe.write_ap(AP_CSW, CSW_32BIT)
                probe.write_ap(AP_TAR, DHCSR)
                probe.write_ap(AP_DRW, DHCSR_HALT)
                probe.write_ap(AP_TAR, DHCSR)
                dhcsr = probe.read_ap(AP_DRW)
                probe.flush()
            except Exception as e:  # WAIT while the bus is busy
                last = e
                probe.write_dp(DP_ABORT, 0x1E)
                continue
            # A real DHCSR read has bits 31:26 clear and S_HALT set.
            if dhcsr >> 26 == 0 and dhcsr & DHCSR_S_HALT:
                break
        else:
            raise SystemExit(f"the core did not halt: DHCSR {dhcsr}, last error {last}")
        print(f"core halted after {attempt} attempt(s): CTRL/STAT {ctrl:#010x}, DHCSR {dhcsr:#010x}")
    finally:
        probe.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
