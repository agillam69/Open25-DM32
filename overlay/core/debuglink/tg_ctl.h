// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors
// Open25 (dev25): talk group lockout and hold over the debug link (radio_p25.h radio_p25_tg_*), for the console's
// right click on a call and its lockout list (sent again on connect: the radio keeps the list in RAM). Receive only.
#ifndef TG_CTL_H
#define TG_CTL_H

#include <stddef.h>
#include <stdint.h>

#define DL_CMD_TG	0x63

// Operations (first payload byte). Little endian. Every answer: status u8, held u16, last u16, n u8, n x tg u16 (the
// lockout list)
enum {
	TG_CTL_LIST = 0,	// nothing
	TG_CTL_LOCK = 1,	// tg u16 (0: the last call's)
	TG_CTL_UNLOCK = 2,	// tg u16
	TG_CTL_CLEAR = 3,	// every lockout
	TG_CTL_HOLD = 4,	// tg u16 (0: the last call's; the held one again: released)
	TG_CTL_RELEASE = 5,	// the hold off
};

size_t tg_ctl_cmd(const uint8_t *req, uint16_t len, uint8_t *out, size_t cap);

#endif
