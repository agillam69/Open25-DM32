// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Open25-DM32 Authors
// P25 Phase 2 receiver: 8 kHz discriminator samples in, slots of dibits out with their superframe place
// (docs/p25-phase2.md 2). Pure and integer only: the caller feeds samples (the board's tap, hal_baseband.h) and gets
// each slot through a hook, in the caller's task.
//
// 8 kHz -> x3 interpolator -> one-symbol integrate and dump (24 kHz, 4 per symbol) -> S-ISCH hunt (normalized
// correlation) -> a T/2 equalizer (9 taps and an offset, LMS: trained on every S-ISCH, decision directed between)
// -> slots of 180 dibits. Symbols are sampled between line samples (linear, the line is 8 times the signal's band), at
// a phase each S-ISCH corrects: its correlation peak to a fraction of a sample, through a second order loop that also
// learns the clocks' rate difference. The sampling point moves smoothly, never in steps the equalizer would see.
#ifndef P25P2_RX_H
#define P25P2_RX_H

#include <stdbool.h>
#include <stdint.h>

#include "p25p2.h"

#define P25P2_RX_LINE		128	// 24 kHz samples kept: a sync (80) and the equalizer's reach, with room
#define P25P2_RX_TAPS		9	// T/2 taps
#define P25P2_RX_POS_NONE	0xFF
#define P25P2_RX_LOST_SLOTS	8	// slots in a row without an ISCH: the sync is gone (240 ms)
// Open25 (dev67rw): ... once the superframe place is known (a real lock, not a chance match): a fade is ridden out for
// this long on the clock the lock learned (720 ms), the equalizer held, so the call picks up again at once after it
#define P25P2_RX_FLY_SLOTS	24

typedef struct {
	// A slot in: its dibits as received (not descrambled), its superframe place (P25P2_RX_POS_NONE until known), the
	// ISCH's corrected bits (-1: not read)
	void (*slot)(const uint8_t dib[P25P2_SLOT_SYMS], uint8_t pos, int8_t isch_errs, void *ctx);
	void (*lost)(void *ctx);	// the sync was lost: hunting again
	void *ctx;
} p25p2_rx_hooks_t;

typedef struct {
	uint32_t samples;	// 8 kHz samples taken
	uint32_t syncs;		// S-ISCHs found while hunting (locks)
	uint32_t slots;		// slots handed out
	uint32_t s_isch, i_isch, isch_bad;
	uint32_t lost;		// locks lost
	uint32_t shifts;	// whole 24 kHz samples the sampling point has moved
	uint32_t sf_known;	// slots handed out with their superframe place
	uint32_t coasts;	// Open25 (dev67rw): sync slots passed on the learned clock (their ISCH not read)
} p25p2_rx_stats_t;

typedef struct {
	const p25p2_rx_hooks_t *hooks;
	p25p2_rx_stats_t st;
	int16_t in[8];			// the interpolator's input, newest last
	int16_t box[4];			// the last four 24 kHz samples
	uint8_t bi;
	int32_t bsum;
	int16_t line[P25P2_RX_LINE];	// one-symbol sums at 24 kHz
	uint32_t ln;			// samples written to the line, ever (wraps after 50 hours)
	bool locked;
	// Hunting: the best correlation above the threshold and where, and how many samples still to look
	int64_t hunt_q;
	uint32_t hunt_at;
	uint8_t hunt_left;
	// Locked
	uint32_t next;			// line index of the next symbol's center
	uint8_t sym;			// its place in the slot
	int32_t gain;			// line -> Q10 symbol levels, Q16
	int32_t frac;			// the sampling point past next, Q8 of a 24 kHz sample (0-255)
	int32_t rate;			// the timing loop's rate term, Q8 a sync
	int32_t w[P25P2_RX_TAPS + 1];	// Q14; the last one weighs a constant 1.0 (the offset)
	bool train;			// this slot's ISCH is the sync: trained on
	uint8_t dib[P25P2_SLOT_SYMS];
	uint8_t pos;			// this slot's superframe place, P25P2_RX_POS_NONE unknown
	bool prev_sync;			// the slot before was an S-ISCH
	bool prev_ok;			// ... and its ISCH was read
	bool pp_sync, pp_ok;		// the same of the slot before that
	int8_t isch_errs;		// this slot's ISCH: bits corrected, -1 not read
	uint8_t miss;			// slots in a row without an ISCH
} p25p2_rx_t;

void p25p2_rx_init(p25p2_rx_t *rx, const p25p2_rx_hooks_t *hooks);
// Forget the signal (a retune): hunting again, nothing reported
void p25p2_rx_reset(p25p2_rx_t *rx);
void p25p2_rx_feed(p25p2_rx_t *rx, const int16_t *s, uint16_t n);

#endif
