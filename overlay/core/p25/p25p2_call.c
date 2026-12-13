// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Open25-DM32 Authors
// P25 Phase 2 call on one logical channel (p25p2_call.h)
#include "p25p2_call.h"

#include <string.h>

#include "config.h"
#include "p25p2_rx.h"
#if CONFIG_DMR
#include "dmr/ambe/ambeFec.h"	// Open25 (dev67rw): a guessed burst's frames checked (built with DMR's voice)
#endif

void p25p2_call_init(p25p2_call_t *c, const p25p2_call_hooks_t *hooks, uint8_t chan, uint32_t wacn, uint16_t sysid,
		     uint16_t nac)
{
	memset(c, 0, sizeof(*c));
	c->hooks = hooks;
	c->chan = chan & 1u;
	c->st.last_op = 0xFF;
	c->st.algid = P25P2_ALG_CLEAR;
	memset(c->seen, 0xFF, sizeof(c->seen));
	c->voice_age = 0xFF;
	p25p2_mask(c->mask, wacn, sysid, nac);
}

static bool scrambled(uint8_t duid)
{
	return duid == P25P2_DUID_4V || duid == P25P2_DUID_2V || duid == P25P2_DUID_SACCH ||
	       duid == P25P2_DUID_FACCH || duid == P25P2_DUID_LCCH_S;
}

static void mac_in(p25p2_call_t *c, uint8_t duid)
{
	uint8_t pdu[P25P2_MAC_BYTES], len;
	int r = p25p2_mac(c->dib, duid, pdu, &len);

	if (r == -1) {
		c->st.mac_rs++;
		return;
	}
	if (r < 0) {
		c->st.mac_crc++;
		return;
	}
	c->st.mac_ok++;
	uint8_t op = p25p2_mac_opcode(pdu);

	c->st.last_op = op;
	switch (op) {
	case P25P2_MAC_PTT: {
		p25p2_ptt_t p;

		p25p2_ptt(pdu, &p);
		c->st.ptt++;
		c->st.algid = p.algid;
		c->enc = p.algid != P25P2_ALG_CLEAR && p.algid != 0;
		break;
	}
	case P25P2_MAC_END_PTT:
		c->st.end++;
		c->enc = false;
		break;
	case P25P2_MAC_IDLE:
		c->st.idle++;
		c->enc = false;
		break;
	case P25P2_MAC_ACTIVE:
		c->st.active++;
		break;
	case P25P2_MAC_HANGTIME:
		c->st.hang++;
		break;
	default:
		break;
	}
	if (c->hooks && c->hooks->mac)
		c->hooks->mac(pdu, len, c->hooks->ctx);
}

void p25p2_call_slot(p25p2_call_t *c, const uint8_t dib[P25P2_SLOT_SYMS], uint8_t pos, int8_t isch_errs)
{
	uint8_t errs;

	if (pos == P25P2_RX_POS_NONE || p25p2_slot_chan(pos) != c->chan) {
		c->st.others++;
		return;
	}
	c->st.ours++;
	if (c->voice_age < 0xFF)
		c->voice_age++;
	memcpy(c->dib, dib, P25P2_SLOT_SYMS);
	int duid = p25p2_duid(c->dib, &errs);
	if (duid < 0) {
		c->st.duid_bad++;
		// Open25 (dev67rw): in a call (a voice burst read within the last superframe, our six slots), a place that
		// carried voice a superframe ago carries voice now: the burst is played (the vocoder's own FEC judges its
		// frames). Anything else unread is dropped as before
		uint8_t was = c->seen[pos % P25P2_SF_SLOTS];

		if (isch_errs < 0 || c->voice_age > 6 || (was != P25P2_DUID_4V && was != P25P2_DUID_2V))
			return;
#if CONFIG_DMR
		// ... and only if it reads as voice: at least half its frames' first code word (Golay 24,12) within one bit
		// error. Random bits (a FACCH, noise) pass that one time in 160 a frame
		uint8_t n = was == P25P2_DUID_4V ? 4 : 2, good = 0;

		p25p2_descramble(c->dib, c->mask, pos);
		for (uint8_t k = 0; k < n; k++) {
			uint8_t frame[P25P2_AMBE_BYTES], bits[AMBE_PARAM_BITS];
			ambe_fec_result_t r;

			p25p2_voice(c->dib, k, frame);
			ambeFecDecode(frame, bits, &r);
			good += !r.c0_failed && r.c0_errors <= 1;
		}
		memcpy(c->dib, dib, P25P2_SLOT_SYMS);	// (scrambled again below, as a read DUID's slot is)
		if (good * 2 < n)
			return;
#else
		return;		// (no check without DMR's FEC: nothing guessed)
#endif
		duid = was;
		c->st.duid_guess++;
	} else {
		c->seen[pos % P25P2_SF_SLOTS] = (uint8_t)duid;
		if (duid == P25P2_DUID_4V || duid == P25P2_DUID_2V)
			c->voice_age = 0;
	}
	if (scrambled((uint8_t)duid))
		p25p2_descramble(c->dib, c->mask, pos);
	switch (duid) {
	case P25P2_DUID_4V:
	case P25P2_DUID_2V: {
		uint8_t n = duid == P25P2_DUID_4V ? 4 : 2;

		if (duid == P25P2_DUID_4V)
			c->st.v4++;
		else
			c->st.v2++;
		for (uint8_t k = 0; k < n; k++) {
			uint8_t frame[P25P2_AMBE_BYTES];

			if (c->enc) {
				c->st.enc_frames++;
				continue;
			}
			p25p2_voice(c->dib, k, frame);
			c->st.frames++;
			if (c->hooks && c->hooks->voice)
				c->hooks->voice(frame, c->hooks->ctx);
		}
		break;
	}
	case P25P2_DUID_FACCH:
	case P25P2_DUID_FACCH_U:
	case P25P2_DUID_SACCH:
	case P25P2_DUID_SACCH_U:
		mac_in(c, (uint8_t)duid);
		break;
	default:
		break;
	}
}
