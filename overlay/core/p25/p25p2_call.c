// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Open25-DM32 Authors
// P25 Phase 2 call on one logical channel (p25p2_call.h)
#include "p25p2_call.h"

#include <string.h>

#include "p25p2_rx.h"

void p25p2_call_init(p25p2_call_t *c, const p25p2_call_hooks_t *hooks, uint8_t chan, uint32_t wacn, uint16_t sysid,
		     uint16_t nac)
{
	memset(c, 0, sizeof(*c));
	c->hooks = hooks;
	c->chan = chan & 1u;
	c->st.last_op = 0xFF;
	c->st.algid = P25P2_ALG_CLEAR;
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

void p25p2_call_slot(p25p2_call_t *c, const uint8_t dib[P25P2_SLOT_SYMS], uint8_t pos)
{
	uint8_t errs;

	if (pos == P25P2_RX_POS_NONE || p25p2_slot_chan(pos) != c->chan) {
		c->st.others++;
		return;
	}
	c->st.ours++;
	memcpy(c->dib, dib, P25P2_SLOT_SYMS);
	int duid = p25p2_duid(c->dib, &errs);
	if (duid < 0) {
		c->st.duid_bad++;
		return;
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
