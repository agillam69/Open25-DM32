// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors
// Talk group lockout and hold over the debug link (tg_ctl.h)
#include "config.h"
#include "debuglink/tg_ctl.h"
#if CONFIG_P25_TRUNK && CONFIG_DEBUGLINK
#include <stdbool.h>
#include "debuglink/dl_frame.h"
#include "radio/radio_p25.h"

static void put16(uint8_t *p, uint16_t v)
{
	p[0] = (uint8_t)v;
	p[1] = (uint8_t)(v >> 8);
}

size_t tg_ctl_cmd(const uint8_t *req, uint16_t len, uint8_t *out, size_t cap)
{
	uint16_t tg = len >= 3 ? (uint16_t)(req[1] | (req[2] << 8)) : 0u;
	uint16_t list[RADIO_P25_LOCKOUTS];
	uint8_t st = DL_ST_OK, n;

	if (len < 1 || cap < 6u + 2u * RADIO_P25_LOCKOUTS) {
		out[0] = DL_ST_BAD_ARG;
		return 1;
	}
	switch (req[0]) {
	case TG_CTL_LIST:
		break;
	case TG_CTL_LOCK:
		if (!tg)
			tg = radio_p25_tg_last();
		if (!tg || !radio_p25_tg_lockout(tg, true))
			st = DL_ST_BAD_ARG;
		break;
	case TG_CTL_UNLOCK:
		radio_p25_tg_lockout(tg, false);
		break;
	case TG_CTL_CLEAR:
		radio_p25_tg_clear_lockouts();
		break;
	case TG_CTL_HOLD:
		if (!tg)
			tg = radio_p25_tg_last();
		if (!tg)
			st = DL_ST_BAD_ARG;
		else
			radio_p25_tg_hold(radio_p25_tg_held() == tg ? 0u : tg);
		break;
	case TG_CTL_RELEASE:
		radio_p25_tg_hold(0);
		break;
	default:
		st = DL_ST_BAD_ARG;
		break;
	}
	n = radio_p25_tg_lockouts(list);
	out[0] = st;
	put16(out + 1, radio_p25_tg_held());
	put16(out + 3, radio_p25_tg_last());
	out[5] = n;
	for (uint8_t i = 0; i < n; i++)
		put16(out + 6 + 2u * i, list[i]);
	return 6u + 2u * n;
}
#endif
