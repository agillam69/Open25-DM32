// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Open25-DM32 Contributors
// The Phase 2 slot tap (p2_tap.h). The radio task writes the ring, the debug link's task reads it: one writer, one
// reader, free-running counts. A reader more than the ring behind skips ahead and counts what it lost.
#include "config.h"
#include "debuglink/p2_tap.h"
#if CONFIG_P25_PHASE2 && CONFIG_DEBUGLINK
#include <stdbool.h>
#include <string.h>
#include "hal_time.h"
#include "debuglink/dl_frame.h"
#include "radio/radio_p25.h"

#define RING	64u		// slots: 1.9 s

typedef struct {
	uint32_t seq;
	uint8_t pos;
	int8_t errs;
	uint8_t d[P2_TAP_DIB_BYTES];
} rec_t;

static rec_t ring[RING];		// 3.3 kB, static: nothing on a task's stack
static volatile uint32_t wr;		// slots written (radio task)
static uint32_t rd;			// slots read (debug link task)
static uint32_t dropped;
static volatile bool armed;
static volatile uint32_t last_read_ms;

void p2_tap_put(const uint8_t dib[180], uint8_t pos, int8_t isch_errs)
{
	if (!armed)
		return;
	if ((uint32_t)(hal_millis() - last_read_ms) > P2_TAP_IDLE_MS) {
		armed = false;
		return;
	}
	uint32_t w = wr;
	rec_t *r = &ring[w % RING];

	r->seq = w;
	r->pos = pos;
	r->errs = isch_errs;
	for (uint8_t i = 0; i < P2_TAP_DIB_BYTES; i++)
		r->d[i] = (uint8_t)((dib[4 * i] & 3u) << 6 | (dib[4 * i + 1] & 3u) << 4 | (dib[4 * i + 2] & 3u) << 2 |
				    (dib[4 * i + 3] & 3u));
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	wr = w + 1u;
}

static void put16(uint8_t *p, uint16_t v)
{
	p[0] = (uint8_t)v;
	p[1] = (uint8_t)(v >> 8);
}

static void put32(uint8_t *p, uint32_t v)
{
	put16(p, (uint16_t)v);
	put16(p + 2, (uint16_t)(v >> 16));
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

size_t p2_tap_cmd(const uint8_t *req, uint16_t len, uint8_t *out, size_t cap)
{
	if (len < 1 || cap < 32) {
		out[0] = DL_ST_BAD_ARG;
		return 1;
	}
	out[0] = DL_ST_OK;
	switch (req[0]) {
	case P2_TAP_STATUS: {
		radio_p25_p2_stats_t s;

		radio_p25_p2_stats(&s);
		out[1] = s.on ? 1u : 0u;
		out[2] = s.slot;
		put32(out + 3, s.wacn);
		put16(out + 7, s.sysid);
		put16(out + 9, s.nac);
		put32(out + 11, s.voice_hz);
		put16(out + 15, s.tg);
		put32(out + 17, wr);
		put32(out + 21, dropped);
		return 25;
	}
	case P2_TAP_READ: {
		arm();
		uint32_t w = wr;

		__atomic_signal_fence(__ATOMIC_SEQ_CST);
		if (w - rd > RING) {
			dropped += w - rd - RING;
			rd = w - RING;
		}
		size_t o = 10;
		uint8_t n = 0;

		while (rd != w && o + P2_TAP_REC <= cap) {
			const rec_t *r = &ring[rd % RING];

			put32(out + o, r->seq);
			out[o + 4] = r->pos;
			out[o + 5] = (uint8_t)r->errs;
			memcpy(out + o + 6, r->d, P2_TAP_DIB_BYTES);
			o += P2_TAP_REC;
			rd++;
			n++;
		}
		put32(out + 1, wr);
		put32(out + 5, dropped);
		out[9] = n;
		return o;
	}
	case P2_TAP_STOP:
		armed = false;
		return 1;
	default:
		out[0] = DL_ST_BAD_ARG;
		return 1;
	}
}
#endif
