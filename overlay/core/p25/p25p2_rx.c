// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Open25-DM32 Authors
// P25 Phase 2 receiver (p25p2_rx.h, docs/p25-phase2.md 2)
#include "p25p2_rx.h"

#include <string.h>

#define LMASK		(P25P2_RX_LINE - 1)
#define SPS		4		// 24 kHz samples a symbol
#define REACH		8		// the equalizer's taps reach this far each side of the center (24 kHz samples)
#define CENTER		(P25P2_RX_TAPS / 2)
#define LVL		1024		// one symbol level, Q10
#define ONE_Q14		16384
#define HUNT_PEAK	4		// samples to keep looking for a better peak after the threshold
// The hunt's threshold: normalized correlation 0.85 at least (r^2 = 0.72, as 72 / 100)
#define HUNT_NUM	72
#define HUNT_DEN	100

_Static_assert((P25P2_RX_LINE & LMASK) == 0, "the line is a power of two");

// x3 interpolator, Q14: phase 0 is the input sample, phases 1 and 2 a third and two thirds of a sample later
static const int16_t interp[2][8] = {
	{ -193, 817, -2617, 13382, 6378, -1792, 527, -118 },
	{ -118, 527, -1792, 6379, 13381, -2617, 817, -193 },
};

// The S-ISCH's 20 symbols, all outer: +1 for +3, -1 for -3 (dibit 01 is +3, 11 is -3)
static int8_t sync_sign(uint8_t k)
{
	uint8_t d = (uint8_t)((P25P2_SYNC >> (2 * (P25P2_ISCH_SYMS - 1 - k))) & 3u);

	return d == 1 ? 1 : -1;
}

static bool sf_sync_slot(uint8_t p)
{
	return (p & 3u) >= 2;	// 2, 3, 6, 7, 10, 11
}

static int16_t at(const p25p2_rx_t *rx, uint32_t i)
{
	return rx->line[i & LMASK];
}

static uint8_t dibit_of(int32_t z)
{
	return z >= 2 * LVL ? 1 : z >= 0 ? 0 : z >= -2 * LVL ? 2 : 3;
}

void p25p2_rx_reset(p25p2_rx_t *rx)
{
	memset(rx->in, 0, sizeof(rx->in));
	memset(rx->box, 0, sizeof(rx->box));
	rx->bi = 0;
	rx->bsum = 0;
	rx->ln = 0;
	rx->locked = false;
	rx->hunt_q = 0;
	rx->hunt_left = 0;
}

void p25p2_rx_init(p25p2_rx_t *rx, const p25p2_rx_hooks_t *hooks)
{
	memset(rx, 0, sizeof(*rx));
	rx->hooks = hooks;
	p25p2_rx_reset(rx);
}

// ── Hunting ──
// The normalized correlation (squared, Q16) of a sync whose last symbol is centered on line index i; 0 below the
// threshold or against the sync's sign
static int64_t sync_q(const p25p2_rx_t *rx, uint32_t i, int32_t *corr_out, int32_t *mean_out)
{
	int64_t corr = 0, sum = 0, sq = 0;

	for (uint8_t k = 0; k < P25P2_ISCH_SYMS; k++) {
		int32_t y = at(rx, i - (uint32_t)(SPS * (P25P2_ISCH_SYMS - 1 - k)));

		corr += sync_sign(k) * y;
		sum += y;
		sq += (int64_t)y * y;
	}
	int64_t e = sq - sum * sum / P25P2_ISCH_SYMS;	// the energy about the mean
	if (corr_out)
		*corr_out = (int32_t)corr;
	if (mean_out)
		*mean_out = (int32_t)(sum / P25P2_ISCH_SYMS);
	if (corr <= 0 || e <= 0 || corr * corr * HUNT_DEN < (int64_t)HUNT_NUM * P25P2_ISCH_SYMS * e)
		return 0;
	return corr * corr * 65536 / (P25P2_ISCH_SYMS * e + 1);
}

static void lock(p25p2_rx_t *rx)
{
	int32_t corr, mean;

	sync_q(rx, rx->hunt_at, &corr, &mean);
	int32_t outer = corr / P25P2_ISCH_SYMS;		// the mean outer level, sign removed
	if (outer < 8)
		return;					// too weak to scale (sync_q said yes on a near-silent line)
	rx->gain = (int32_t)(((int64_t)3 * LVL << 16) / outer);
	memset(rx->w, 0, sizeof(rx->w));
	rx->w[CENTER] = ONE_Q14;
	// The offset: the mean takes it away (the line's mean, scaled, in Q14 of a Q10 input of 1.0)
	rx->w[P25P2_RX_TAPS] = (int32_t)(-(((int64_t)mean * rx->gain) >> 16) * (ONE_Q14 / LVL));
	rx->next = rx->hunt_at - (uint32_t)(SPS * (P25P2_ISCH_SYMS - 1));
	rx->frac = 0;
	rx->rate = 0;
	rx->sym = 0;
	rx->train = true;
	rx->pos = P25P2_RX_POS_NONE;
	rx->prev_ok = false;
	rx->prev_sync = false;
	rx->pp_ok = rx->pp_sync = false;
	rx->isch_errs = -1;
	rx->miss = 0;
	rx->locked = true;
	rx->st.syncs++;
}

static void hunt(p25p2_rx_t *rx)
{
	uint32_t i = rx->ln - 1;

	if (rx->ln < SPS * P25P2_ISCH_SYMS + REACH)
		return;
	int64_t q = sync_q(rx, i, NULL, NULL);
	if (rx->hunt_left) {
		if (q > rx->hunt_q) {
			rx->hunt_q = q;
			rx->hunt_at = i;
		}
		if (--rx->hunt_left == 0) {
			rx->hunt_q = 0;
			lock(rx);
		}
	} else if (q > 0) {
		rx->hunt_q = q;
		rx->hunt_at = i;
		rx->hunt_left = HUNT_PEAK;
	}
}

// ── Locked ──
static void lose(p25p2_rx_t *rx)
{
	rx->locked = false;
	rx->hunt_q = 0;
	rx->hunt_left = 0;
	rx->st.lost++;
	if (rx->hooks && rx->hooks->lost)
		rx->hooks->lost(rx->hooks->ctx);
}

// The slot's ISCH is in (its first 20 dibits): its place in the superframe
static void isch_in(p25p2_rx_t *rx)
{
	p25p2_isch_t is;
	int r = p25p2_isch(rx->dib, &is);
	uint8_t pred = rx->pos;

	rx->pp_ok = rx->prev_ok;
	rx->pp_sync = rx->prev_sync;
	if (r < 0) {
		rx->st.isch_bad++;
		rx->miss++;
		rx->prev_ok = false;
		return;
	}
	rx->miss = 0;
	if (is.sync) {
		rx->st.s_isch++;
		if (pred != P25P2_RX_POS_NONE && !sf_sync_slot(pred))
			rx->pos = P25P2_RX_POS_NONE;
	} else {
		rx->st.i_isch++;
		// The first of an I-ISCH pair follows a sync, the second follows the first
		uint8_t cand = P25P2_RX_POS_NONE;

		if (rx->prev_ok)
			cand = (uint8_t)(is.loc * 4u + (rx->prev_sync ? 0u : 1u));
		else if (pred != P25P2_RX_POS_NONE && !sf_sync_slot(pred) && pred / 4u == is.loc)
			cand = pred;
		rx->pos = cand;
	}
	rx->prev_ok = true;
	rx->prev_sync = is.sync;
	rx->isch_errs = (int8_t)r;
}

static void slot_out(p25p2_rx_t *rx)
{
	rx->st.slots++;
	if (rx->pos != P25P2_RX_POS_NONE)
		rx->st.sf_known++;
	if (rx->hooks && rx->hooks->slot)
		rx->hooks->slot(rx->dib, rx->pos, rx->isch_errs, rx->hooks->ctx);
}

// The sampling point moved by frac's whole samples
static void frac_norm(p25p2_rx_t *rx)
{
	while (rx->frac >= 256) {
		rx->next++;
		rx->frac -= 256;
		rx->st.shifts++;
	}
	while (rx->frac < 0) {
		rx->next--;
		rx->frac += 256;
		rx->st.shifts++;
	}
}

// An S-ISCH just in: its correlation around where it was sampled (the raw line, so the equalizer doesn't move it), the
// peak found to a fraction of a sample, and the sampling phase corrected through a proportional and integral loop
// (gains 1/4 and 1/32 a sync: damped, and a steady clock offset is followed without lag)
static void timing(p25p2_rx_t *rx)
{
	uint32_t end = rx->next - SPS;	// the sync's last symbol, as sampled (plus frac)
	int32_t c[5];
	uint8_t best = 0;

	for (uint8_t d = 0; d < 5; d++) {
		int32_t corr = 0;

		for (uint8_t k = 0; k < P25P2_ISCH_SYMS; k++)
			corr += sync_sign(k) * at(rx, end + d - 2u - (uint32_t)(SPS * (P25P2_ISCH_SYMS - 1 - k)));
		c[d] = corr;
	}
	for (uint8_t d = 1; d < 5; d++)
		if (c[d] > c[best])
			best = d;
	if (c[best] <= 0)
		return;
	int32_t peak = ((int32_t)best - 2) * 256;	// Q8, from next
	if (best > 0 && best < 4) {
		int32_t den = c[best - 1] - 2 * c[best] + c[best + 1];	// negative at a peak

		if (den < 0) {
			int32_t f = (int32_t)((int64_t)128 * (c[best - 1] - c[best + 1]) / den);

			peak += f > 128 ? 128 : f < -128 ? -128 : f;
		}
	}
	int32_t err = peak - rx->frac;

	rx->rate += err / 32;
	if (rx->rate > 128)
		rx->rate = 128;		// half a sample a sync: 1500 ppm, far past any radio
	else if (rx->rate < -128)
		rx->rate = -128;
	rx->frac += err / 4 + rx->rate;
	frac_norm(rx);
}

// The next slot: whether its ISCH is the sync, to train on it
static void slot_next(p25p2_rx_t *rx)
{
	if (rx->pos != P25P2_RX_POS_NONE) {
		rx->pos = (uint8_t)((rx->pos + 1u) % P25P2_SF_SLOTS);
		rx->train = sf_sync_slot(rx->pos);
	} else {
		// I I S S I I S S: a sync comes next exactly when the slot before this one had an I-ISCH
		rx->train = rx->prev_ok && rx->pp_ok && !rx->pp_sync;
	}
	rx->sym = 0;
	rx->isch_errs = -1;
}

static void symbol(p25p2_rx_t *rx)
{
	int32_t y[P25P2_RX_TAPS];
	int64_t acc = (int64_t)rx->w[P25P2_RX_TAPS] * LVL;

	for (uint8_t j = 0; j < P25P2_RX_TAPS; j++) {
		uint32_t i = rx->next + 2u * j - 2u * CENTER;
		int32_t v = (at(rx, i) * (256 - rx->frac) + at(rx, i + 1u) * rx->frac) >> 8;

		y[j] = (int32_t)(((int64_t)v * rx->gain) >> 16);
		if (y[j] > 16 * LVL)
			y[j] = 16 * LVL;
		else if (y[j] < -16 * LVL)
			y[j] = -16 * LVL;
		acc += (int64_t)rx->w[j] * y[j];
	}
	int32_t z = (int32_t)(acc >> 14);
	bool known = rx->train && rx->sym < P25P2_ISCH_SYMS;
	int32_t d = known ? 3 * LVL * sync_sign(rx->sym) : z >= 2 * LVL ? 3 * LVL : z >= 0 ? LVL : z >= -2 * LVL ? -LVL : -3 * LVL;
	int32_t e = d - z;
	uint8_t sh = known ? 13 : 15;
	// Open25 (dev67rw): the equalizer learns only from what it can trust. The known sync while the ISCHs are being read
	// (not one slot lost more); a decision only after a good ISCH, and only far from a decision boundary (a symbol
	// near one is as likely the other level). In a fade it keeps what it learned instead of learning the noise
	bool learn = known ? rx->miss <= 1 : rx->miss == 0 && e <= 3 * LVL / 4 && e >= -3 * LVL / 4;

	if (e > 4 * LVL)
		e = 4 * LVL;
	else if (e < -4 * LVL)
		e = -4 * LVL;
	if (learn) {
		for (uint8_t j = 0; j < P25P2_RX_TAPS; j++)
			rx->w[j] += (e * y[j]) >> sh;
		rx->w[P25P2_RX_TAPS] += (e * LVL) >> sh;
	}
	rx->dib[rx->sym] = dibit_of(z);
	rx->next += SPS;
	if (++rx->sym == P25P2_ISCH_SYMS) {
		isch_in(rx);
		// Open25 (dev67rw): a real lock (its superframe place known) rides out a fade longer
		if (rx->miss >= (rx->pos != P25P2_RX_POS_NONE ? P25P2_RX_FLY_SLOTS : P25P2_RX_LOST_SLOTS)) {
			lose(rx);
			return;
		}
		if (rx->prev_ok && rx->prev_sync) {
			timing(rx);
		} else if (rx->isch_errs < 0 && rx->train && rx->pos != P25P2_RX_POS_NONE) {
			// A sync slot whose ISCH wasn't read: the clocks' rate difference still moves the sampling point, as
			// the loop learned it
			rx->st.coasts++;
			rx->frac += rx->rate;
			frac_norm(rx);
		}
	}
	if (rx->sym == P25P2_SLOT_SYMS) {
		slot_out(rx);
		slot_next(rx);
	}
}

static void push24(p25p2_rx_t *rx, int32_t v)
{
	if (v > 32767)
		v = 32767;
	else if (v < -32768)
		v = -32768;
	rx->bsum += v - rx->box[rx->bi];
	rx->box[rx->bi] = (int16_t)v;
	rx->bi = (uint8_t)((rx->bi + 1u) & 3u);
	rx->line[rx->ln & LMASK] = (int16_t)(rx->bsum / 4);
	rx->ln++;
	if (!rx->locked) {
		hunt(rx);
		return;
	}
	while (rx->locked && (int32_t)(rx->ln - 1u - (rx->next + REACH + 1u)) >= 0)
		symbol(rx);
}

void p25p2_rx_feed(p25p2_rx_t *rx, const int16_t *s, uint16_t n)
{
	for (uint16_t i = 0; i < n; i++) {
		memmove(&rx->in[0], &rx->in[1], 7 * sizeof(rx->in[0]));
		rx->in[7] = s[i];
		rx->st.samples++;
		push24(rx, rx->in[3]);
		for (uint8_t p = 0; p < 2; p++) {
			int32_t acc = 0;

			for (uint8_t t = 0; t < 8; t++)
				acc += (int32_t)interp[p][t] * rx->in[t];
			push24(rx, acc >> 14);
		}
	}
}
