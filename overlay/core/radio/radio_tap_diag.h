// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors

// Open25 (dev31): the receive tap seen from the Phase 2 stall watch (radio_p25.c). The board's platform defines both
// functions; radio_p25.c has weak ones that say there is none (the host, boards without the HR_C7000 tap)
#ifndef RADIO_TAP_DIAG_H
#define RADIO_TAP_DIAG_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
	uint32_t halves, overruns, no_half, sys_ints, sys_stuck;	// the tap's counters since it started
	uint8_t flags;		// 1 tap on, 2 copy set-up, 4 suspended (the chip left DMR), 8 the glue in DMR
	uint32_t mode, mask, list, audio, sw, l2;	// WORK_MODE, SYS_INTERP_MASK/LIST, AUDIO_CONTROL, FM_ADDR_SW, LAYER2
} radio_tap_diag_t;

// The tap's state now: false when there is no tap
bool radio_tap_diag(radio_tap_diag_t *d);
// The copy set-up written again (the tap on, the chip in DMR): false when it could not be
bool radio_tap_rearm(void);
// Open25 (dev40rw): the speaker stream without the mic PCM while on (the mic stops the receive copy). The
// platform's; a weak one in radio_p25.c does nothing
void radio_tap_quiet_mic(bool on);

#endif
