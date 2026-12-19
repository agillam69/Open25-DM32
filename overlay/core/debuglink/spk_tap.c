// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors
// The speaker tap (spk_tap.h). The audio driver's context writes the ring, the debug link's task reads it: one writer,
// one reader, free-running block counts. A reader more than the ring behind skips ahead and counts what it lost.
#include "config.h"
#include "debuglink/spk_tap.h"

#if CONFIG_SPK_TAP
#include <stdbool.h>
#include <string.h>
#include "hal_time.h"
#include "debuglink/dl_frame.h"

#define TAP_BLOCKS	32u		// 640 ms
#define TAP_REC		(4u + 2u + 1u + SPK_TAP_BLOCK_BYTES)

typedef struct {
	uint32_t seq;
	int16_t pred;
	uint8_t idx;
	uint8_t d[SPK_TAP_BLOCK_BYTES];
} tap_blk_t;

static tap_blk_t ring[TAP_BLOCKS];
static volatile uint32_t wr;		// blocks written (audio context)
static uint32_t rd;			// blocks read (debug link task)
static uint32_t dropped;
static volatile bool armed;
static volatile uint32_t last_read_ms;
static int16_t enc_pred;
static uint8_t enc_idx;

static const hal_audio_t *hw;
static hal_audio_t wrapped;
static audio_block_cb_t volatile user_cb;
static void *volatile user_ctx;

static const int16_t step_tab[89] = {
	7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97,
	107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
	876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871,
	5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
	27086, 29794, 32767 };
static const int8_t idx_tab[16] = { -1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8 };

static uint8_t ima(int16_t s)
{
	int32_t step = step_tab[enc_idx];
	int32_t diff = (int32_t)s - enc_pred;
	int32_t vp = step >> 3;
	uint8_t code = 0;

	if (diff < 0) {
		code = 8;
		diff = -diff;
	}
	if (diff >= step) {
		code |= 4;
		diff -= step;
		vp += step;
	}
	step >>= 1;
	if (diff >= step) {
		code |= 2;
		diff -= step;
		vp += step;
	}
	step >>= 1;
	if (diff >= step) {
		code |= 1;
		vp += step;
	}
	int32_t p = (int32_t)enc_pred + ((code & 8u) ? -vp : vp);
	enc_pred = (int16_t)(p > 32767 ? 32767 : p < -32768 ? -32768 : p);
	int32_t i = (int32_t)enc_idx + idx_tab[code];
	enc_idx = (uint8_t)(i < 0 ? 0 : i > 88 ? 88 : i);
	return code;
}

static void tap_block(const int16_t *mic, int16_t *spk, void *ctx)
{
	(void)ctx;
	audio_block_cb_t cb = user_cb;

	if (cb != NULL) {
		cb(mic, spk, user_ctx);
	}
	if (!armed) {
		return;
	}
	if ((uint32_t)(hal_millis() - last_read_ms) > SPK_TAP_IDLE_MS) {
		armed = false;
		return;
	}
	uint32_t w = wr;
	tap_blk_t *b = &ring[w % TAP_BLOCKS];

	b->seq = w;
	b->pred = enc_pred;
	b->idx = enc_idx;
	for (uint32_t i = 0; i < SPK_TAP_BLOCK_BYTES; i++) {
		uint8_t lo = ima(spk[2u * i]);
		uint8_t hi = ima(spk[2u * i + 1u]);
		b->d[i] = (uint8_t)(lo | (uint8_t)(hi << 4));
	}
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	wr = w + 1u;
}

static bool w_start(audio_block_cb_t cb, void *ctx)
{
	user_ctx = ctx;
	user_cb = cb;
	return hw->start(tap_block, NULL);
}

const hal_audio_t *spk_tap_wrap(const hal_audio_t *h)
{
	if (h == NULL) {
		return NULL;
	}
	if (hw == NULL) {
		hw = h;
		wrapped = *h;
		wrapped.start = w_start;
	}
	return &wrapped;
}

static void put32(uint8_t *p, uint32_t v)
{
	p[0] = (uint8_t)v;
	p[1] = (uint8_t)(v >> 8);
	p[2] = (uint8_t)(v >> 16);
	p[3] = (uint8_t)(v >> 24);
}

static void arm(void)
{
	last_read_ms = hal_millis();
	if (!armed) {
		rd = wr;
		dropped = 0;
		armed = true;
	}
}

#if CONFIG_P25_TRUNK
#include "p25/p25_tsbk.h"

size_t p25_mot_cmd(const uint8_t *req, uint16_t len, uint8_t *out, size_t cap)
{
	uint32_t seen[2], blocks, grants;

	if (len < 1 || req[0] > 2 || cap < 18u) {
		out[0] = DL_ST_BAD_ARG;
		return 1;
	}
	if (req[0] != 0)
		p25_tsbk_motorola(req[0] == 1);
	p25_tsbk_motorola_stats(seen, &blocks, &grants);
	out[0] = DL_ST_OK;
	out[1] = p25_tsbk_motorola_on() ? 1u : 0u;
	put32(out + 2, seen[0]);
	put32(out + 6, seen[1]);
	put32(out + 10, blocks);
	put32(out + 14, grants);
	size_t o = 18;
	for (uint8_t i = 0; i < P25_MOT_PATCHES; i++) {
		uint16_t mem[P25_MOT_MEMBERS];
		uint16_t sg = p25_tsbk_patch_entry(i, mem);

		uint8_t k = 0;

		while (sg && k < P25_MOT_MEMBERS && o + 14u <= cap) {	// rows of six, the empty places left out
			uint8_t n = 0;

			for (; k < P25_MOT_MEMBERS && n < 6; k++) {
				if (!mem[k])
					continue;
				out[o + 2u + 2u * n] = (uint8_t)mem[k];
				out[o + 3u + 2u * n] = (uint8_t)(mem[k] >> 8);
				n++;
			}
			if (!n)
				break;
			memset(out + o + 2u + 2u * n, 0, 12u - 2u * n);
			out[o] = (uint8_t)sg;
			out[o + 1u] = (uint8_t)(sg >> 8);
			o += 14u;
		}
	}
	return o;
}
#endif

size_t spk_tap_cmd(const uint8_t *req, uint16_t len, uint8_t *out, size_t cap)
{
	if (len < 1 || cap < 16) {
		out[0] = DL_ST_BAD_ARG;
		return 1;
	}
	out[0] = DL_ST_OK;
	switch (req[0]) {
	case SPK_TAP_STATUS:
		out[1] = armed ? 1u : 0u;
		put32(out + 2, wr);
		put32(out + 6, dropped);
		return 10;
	case SPK_TAP_START:
		arm();
		out[1] = (uint8_t)AUDIO_RATE_HZ;
		out[2] = (uint8_t)(AUDIO_RATE_HZ >> 8);
		out[3] = (uint8_t)AUDIO_BLOCK_SAMPLES;
		out[4] = (uint8_t)(AUDIO_BLOCK_SAMPLES >> 8);
		return 5;
	case SPK_TAP_READ: {
		arm();
		uint32_t w = wr;
		__atomic_signal_fence(__ATOMIC_SEQ_CST);
		if (w - rd > TAP_BLOCKS - 2u) {
			dropped += w - rd - 4u;
			rd = w - 4u;
		}
		size_t o = 10;
		uint8_t n = 0;
		while (rd != w && o + TAP_REC <= cap) {
			const tap_blk_t *b = &ring[rd % TAP_BLOCKS];
			put32(out + o, b->seq);
			out[o + 4] = (uint8_t)((uint16_t)b->pred);
			out[o + 5] = (uint8_t)((uint16_t)b->pred >> 8);
			out[o + 6] = b->idx;
			memcpy(out + o + 7, b->d, SPK_TAP_BLOCK_BYTES);
			o += TAP_REC;
			rd++;
			n++;
		}
		put32(out + 1, w);
		put32(out + 5, dropped);
		out[9] = n;
		return o;
	}
	case SPK_TAP_STOP:
		armed = false;
		return 1;
	default:
		out[0] = DL_ST_BAD_ARG;
		return 1;
	}
}

#else
typedef int spk_tap_unused_t;	// an empty unit is not ISO C
#endif
