// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors
// The Phase 2 slot tap (CONFIG_P25_PHASE2): every slot the radio's Phase 2 receiver demodulates on a two-slot voice
// channel (core/p25/p25p2_rx.h), read by a PC over the debug link, which does the decoding (docs/p25-phase2.md 6).
// 51 bytes a 30 ms slot, 1.7 kB/s: it fits a 115200 baud K1 cable beside the speaker tap. Receive only.
#ifndef P2_TAP_H
#define P2_TAP_H

#include <stddef.h>
#include <stdint.h>

#define DL_CMD_P2_TAP	0x61

// Operations (first payload byte). Little endian
enum {
	// -> on u8 (a two-slot channel now), slot u8 (the grant's: 0/1), wacn u32, sysid u16, nac u16 (the scrambling's
	//    seed), voice_hz u32, tg u16, written u32, dropped u32
	P2_TAP_STATUS = 0,
	// -> written u32, dropped u32, n u8, then n x (seq u32, pos u8 (superframe slot 0-11, 0xFF unknown), isch_errs i8
	//    (-1 not read), 45 bytes: the slot's 180 dibits as received (not descrambled), four a byte, first in the top
	//    bits). Arms the tap when it is off
	P2_TAP_READ = 2,
	P2_TAP_STOP = 3,
	// Open25 (dev24): the raw sample capture (radio_p25.h P2_RAW_*). ARM: the next two-slot visit's first samples are
	// kept -> state u8. RAW: offset u32 (samples) -> state u8, n u16 (held), slot u8, wacn u32, sysid u16, nac u16,
	// voice_hz u32, tg u16, offset u32, count u8, then count x i16 (only once DONE; count 0 before)
	P2_TAP_RAW_ARM = 4,
	P2_TAP_RAW = 5,
	// Open25 (dev41rw): mode u8 (optional: radio_p25.h RADIO_P2_PLAY_*, set) -> mode u8, the one in force
	P2_TAP_PLAY = 6,
};
#define P2_TAP_RAW_HDR	24u

#define P2_TAP_DIB_BYTES	45
#define P2_TAP_REC		(4u + 1u + 1u + P2_TAP_DIB_BYTES)
#define P2_TAP_IDLE_MS		3000u	// no READ for this long: the tap stops by itself

// Radio task: a slot in (from the receiver's hook)
void p2_tap_put(const uint8_t dib[180], uint8_t pos, int8_t isch_errs);
size_t p2_tap_cmd(const uint8_t *req, uint16_t len, uint8_t *out, size_t cap);

#endif
