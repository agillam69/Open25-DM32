// SPDX-License-Identifier: MIT AND PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 The RadioFoundry Authors
// Copyright (c) 2026 Open25-DM32 Contributors
// P25 channels and systems in the codeplug (p25_codeplug.h, docs/spec/p25-codeplug.md)
#include <string.h>
#include "config.h"
#include "p25/p25_codeplug.h"
#include "codeplug/codeplug_tag.h"
#include "codeplug/codeplug_records.h"
#include "codeplug/codeplug_kv.h"

#if CONFIG_P25

static uint16_t rd16(const uint8_t *b, int len, int at)
{
	return at + 2 <= len ? (uint16_t)(b[at] | (b[at + 1] << 8)) : 0u;
}

static uint32_t rd32(const uint8_t *b, int len, int at)
{
	return at + 4 <= len ? (uint32_t)rd16(b, len, at) | ((uint32_t)rd16(b, len, at + 2) << 16) : 0u;
}

static void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }

// A NAC field: its value when set, else dflt. A value the field can't hold reads as dflt too
static uint16_t nac_field(uint16_t f, uint16_t dflt)
{
	return (f & P25_CP_NAC_SET) != 0 && (f & 0x7000u) == 0 ? (uint16_t)(f & 0x0FFFu) : dflt;
}

void p25_conv_decode(const uint8_t *b, int len, p25_conv_t *out)
{
	uint8_t sq = len >= 1 ? (uint8_t)(b[0] & 0x03u) : 0u;
	out->squelch = sq == P25_SQUELCH_SELECTIVE ? P25_SQUELCH_SELECTIVE : P25_SQUELCH_NORMAL;
	uint16_t rx = nac_field(rd16(b, len, 1), P25_NAC_DEFAULT);
	if (rx == P25_NAC_REPEAT_ANY) {
		rx = P25_NAC_DEFAULT;		// a repeater's value, never a radio's
	}
	uint16_t tx_dflt = rx == P25_NAC_ANY ? P25_NAC_DEFAULT : rx;
	uint16_t tx = nac_field(rd16(b, len, 3), tx_dflt);
	if (tx == P25_NAC_ANY || tx == P25_NAC_REPEAT_ANY) {
		tx = tx_dflt;			// "any" is no value to send
	}
	out->rx_nac = rx;
	out->tx_nac = tx;
}

void p25_conv_encode(const p25_conv_t *c, uint8_t out[P25_CP_CONV_LEN])
{
	out[0] = c->squelch == P25_SQUELCH_SELECTIVE ? P25_SQUELCH_SELECTIVE : P25_SQUELCH_NORMAL;
	uint16_t tx_dflt = c->rx_nac == P25_NAC_ANY ? P25_NAC_DEFAULT : c->rx_nac;
	wr16(&out[1], c->rx_nac == P25_NAC_DEFAULT ? 0u : (uint16_t)(P25_CP_NAC_SET | (c->rx_nac & 0x0FFFu)));
	wr16(&out[3], c->tx_nac == tx_dflt ? 0u : (uint16_t)(P25_CP_NAC_SET | (c->tx_nac & 0x0FFFu)));
}

#if CONFIG_CPS_RFKV_ONLY
static bool native_conv_params(const uint8_t *b, int len)
{
	// Retired explicit-TG parameters have a different owner than the native contact.
	return len < 8 || (b[5] & 1u) == 0;
}
#endif

uint32_t p25_unit_id_decode(const uint8_t *b, int len, uint32_t dmr_id)
{
	uint32_t id = len >= 4 ? rd32(b, len, 0) : 0u;
	return id >= 1u && id <= P25_CP_UNIT_MAX ? id : dmr_id;
}

uint32_t p25_radio_unit_id(uint32_t dmr_id)
{
	uint8_t b[8];
	return p25_unit_id_decode(b, codeplug_mode_settings(CODEPLUG_KIND_P25, b, sizeof b), dmr_id);
}

// Our unit ID: the channel's (the record's own ID), else own (a system's, 0 = none), else the radio-wide P25 one, else the
// DMR ID
static uint32_t unit_id(const channel_t *ch, uint32_t own)
{
	if (ch->dmr_id != 0u) {
		return ch->dmr_id;
	}
	if (own >= 1u && own <= P25_CP_UNIT_MAX) {
		return own;
	}
	return p25_radio_unit_id(codeplug_dmr_id());
}

// The talk target from the record's contact (2): a group, a unit, all call; none = talk group 1
static void talk_target(const channel_t *ch, uint32_t *target, bool *unit)
{
	contact_t c;
#if CONFIG_DMR
	uint16_t idx = codeplug_channel_talk_contact(ch);	// the contact, else the RX group list's first group
#else
	uint16_t idx = ch->contact;
#endif
	*target = P25_CP_TG_DEFAULT;
	*unit = false;
	if (idx == 0u || !codeplug_contact(idx, &c)) {
		return;
	}
	if (c.type == CONTACT_ALL_CALL) {
		*target = P25_CP_TG_ALL;
	} else if (c.type == CONTACT_PRIVATE) {
		*target = c.id;
		*unit = true;
	} else if (c.id >= 1u && c.id <= 0xFFFFu) {
		*target = c.id;
	}
}

bool p25_conv_params(uint16_t number, const channel_t *ch, p25_conv_t *out)
{
	uint8_t b[P25_CP_CONV_LEN + 8u + CODEPLUG_TAG_HEAD_MAX];
	const int cap = (int)(sizeof b - CODEPLUG_TAG_HEAD_MAX);
	if (ch->kind != CODEPLUG_KIND_P25) {
		return false;
	}
	int len = codeplug_tag_params(number, ch, b, (uint16_t)cap);
	if (len < 0) {
		return false;
	}
#if CONFIG_CPS_RFKV_ONLY
	// Refuse them instead of silently selecting a different talk target; start fresh.
	if (!native_conv_params(b, len)) {
		return false;
	}
#endif
	p25_conv_decode(b, len < cap ? len : cap, out);
	return true;
}

bool p25_conv_load(uint16_t number, const channel_t *ch, p25_conv_cfg_t *out)
{
	if (!p25_conv_params(number, ch, &out->conv)) {
		return false;
	}
	out->unit_id = unit_id(ch, 0u);
	talk_target(ch, &out->target, &out->target_unit);
	// Talkaround (2): the record's direct mode turns it on; clear, it is on where RX and TX are one frequency
	out->talkaround = ch->rx_hz == ch->tx_hz || ch->dmo;
	return true;
}

bool p25_conv_save(uint16_t number, const channel_t *ch, const p25_conv_t *conv)
{
#if CONFIG_CPS_RFKV_ONLY
	uint8_t previous[8u + CODEPLUG_TAG_HEAD_MAX];
	int len = codeplug_tag_params(number, ch, previous, 8u);
	if (!native_conv_params(previous, len)) {
		return false;	// a prefix rewrite would preserve the incompatible talkgroup owner
	}
#endif
	channel_t c = *ch;
	uint8_t blk[P25_CP_CONV_LEN];
	// A channel of the kind already keeps the system it names
	uint8_t system = ch->kind == CODEPLUG_KIND_P25 ? ch->system : CODEPLUG_SYSTEM_NONE;
	codeplug_tag_t t = { .kind = CODEPLUG_KIND_P25, .system = system, .flags = ch->rx_only ? 0u : CODEPLUG_TAG_TX };
	// The safe stand-in: DMR, receive only (the tag carries transmit allowed). Under a tag that says the base record
	// is a channel of its own, codeplug_set_channel keeps that channel's mode instead
	c.kind = CODEPLUG_KIND_P25;
	c.system = system;
	c.mode = RADIO_MODE_DMR;
	c.rx_only = true;
	p25_conv_encode(conv, blk);
	// A tag of the kind that followed the record keeps its fallback, its other flags and what it stores after this
	// block (an editor's or a later firmware's); else a new one
	return codeplug_set_channel(number, &c) && (codeplug_tag_rewrite(number, c.name, &t, blk, sizeof blk) ||
						     codeplug_tag_write(number, c.name, &t, blk, sizeof blk));
}

#if CONFIG_P25_TRUNK

static void wr32(uint8_t *p, uint32_t v) { wr16(p, (uint16_t)v); wr16(p + 2, (uint16_t)(v >> 16)); }

void p25_tsys_decode(const uint8_t *b, int len, p25_tsys_t *out)
{
	uint32_t w = len >= 3 ? (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) : 0u;
	out->wacn = w == P25_CP_WACN_ANY ? w : (w & 0xFFFFFu);
	uint16_t s = rd16(b, len, 3);
	out->sysid = s == P25_CP_SYSID_ANY ? s : (uint16_t)(s & 0x0FFFu);
	out->cc_nac = nac_field(rd16(b, len, 5), P25_NAC_ANY);
	out->options = len >= 8 ? (uint8_t)(b[7] & (P25_TSYS_SKIP_ENC | P25_TSYS_PLAN_ONLY | P25_TSYS_NO_REG | P25_TSYS_SITE_SCAN |
						       P25_TSYS_MOTOROLA | P25_TSYS_LINGER)) : 0u;
	out->hold_s = len >= 9 ? b[8] : 0u;
	out->roam_dbm = len >= 10 ? (int8_t)b[9] : 0;
}

void p25_tsys_encode(const p25_tsys_t *s, uint8_t out[P25_CP_TSYS_LEN])
{
	out[0] = (uint8_t)s->wacn;
	out[1] = (uint8_t)(s->wacn >> 8);
	out[2] = (uint8_t)(s->wacn >> 16);
	wr16(&out[3], s->sysid);
	wr16(&out[5], s->cc_nac == P25_NAC_ANY ? 0u : (uint16_t)(P25_CP_NAC_SET | (s->cc_nac & 0x0FFFu)));
	out[7] = s->options;
	out[8] = s->hold_s;
	out[9] = (uint8_t)s->roam_dbm;
}

void p25_site_decode(const uint8_t *b, int len, p25_site_t *out)
{
	out->rfss = len >= 1 ? b[0] : P25_CP_UNKNOWN;
	out->site = len >= 2 ? b[1] : P25_CP_UNKNOWN;
}

void p25_ctl_decode(const uint8_t *b, int len, p25_ctl_t *out)
{
	out->chan = rd16(b, len, 0);
	out->rx_hz = rd32(b, len, 2);
	out->tx_hz = rd32(b, len, 6);
}

void p25_iden_decode(const uint8_t *b, int len, p25_iden_t *out)
{
	out->base_hz = rd32(b, len, 0);
	out->spacing_hz = rd32(b, len, 4);
	out->tx_offset_hz = (int32_t)rd32(b, len, 8);
	out->bw_hz = rd32(b, len, 12);
	out->type = len >= 17 && b[16] == P25_IDEN_TDMA ? P25_IDEN_TDMA : P25_IDEN_FDMA;
	out->slots = out->type == P25_IDEN_TDMA ? (len >= 18 && b[17] != 0u ? b[17] : 2u) : 1u;
}

void p25_iden_encode(const p25_iden_t *i, uint8_t out[P25_CP_IDEN_LEN])
{
	wr32(&out[0], i->base_hz);
	wr32(&out[4], i->spacing_hz);
	wr32(&out[8], (uint32_t)i->tx_offset_hz);
	wr32(&out[12], i->bw_hz);
	out[16] = i->type;
	out[17] = i->type == P25_IDEN_TDMA ? i->slots : 0u;
}

#if CONFIG_DMR
// Open25: the record's RX group list widens what is followed (p25-codeplug.md 4): its group contacts' talk groups,
// the talk group and repeats left out. Static buffers and a frame of its own: p25_trunk_load runs deep in the start-up
// task's stack (a 110-byte frame there restarted the radio at power-on). Only the start-up and radio tasks call it,
// never at once
static listen_list_t list_gl;
static contact_t list_c;

__attribute__((noinline)) static void list_groups(const channel_t *ch, uint16_t talk_group, uint16_t *groups,
						   uint8_t *ngroups)
{
	if (ch->listen_list == 0u || !codeplug_listen_list(ch->listen_list, &list_gl)) {
		return;
	}
	for (uint8_t i = 0; i < list_gl.count && i < CODEPLUG_LIST_LEN && *ngroups < P25_CP_GROUPS_MAX; i++) {
		if (list_gl.contacts[i] == 0u || !codeplug_contact(list_gl.contacts[i], &list_c) ||
		    list_c.type != CONTACT_GROUP || list_c.id < 1u || list_c.id > 0xFFFFu || list_c.id == talk_group) {
			continue;
		}
		bool dup = false;
		for (uint8_t k = 0; k < *ngroups; k++) {
			dup = dup || groups[k] == (uint16_t)list_c.id;
		}
		if (!dup) {
			groups[(*ngroups)++] = (uint16_t)list_c.id;
		}
	}
}
#endif

// The channel's talk group, follow-all and RX group list (p25_trunk_load's last part)
static void trunk_groups(uint16_t number, const channel_t *ch, uint16_t *talk_group, bool *follow_all,
			 uint16_t *groups, uint8_t *ngroups)
{
	uint32_t tg;
	bool unit;
	talk_target(ch, &tg, &unit);
	*talk_group = unit ? (uint16_t)P25_CP_TG_DEFAULT : (uint16_t)tg;
	uint8_t p[1 + CODEPLUG_TAG_HEAD_MAX];
	int n = codeplug_tag_params(number, ch, p, 1);
	*follow_all = n >= 1 && (p[0] & P25_TCH_FOLLOW_ALL) != 0;
	*ngroups = 0;
#if CONFIG_DMR
	if (!*follow_all) {
		list_groups(ch, *talk_group, groups, ngroups);
	}
#else
	(void)groups;
#endif
}

bool p25_trunk_groups(uint16_t number, const channel_t *ch, p25_trunk_groups_t *out)
{
	codeplug_tag_t t;
	if (ch->kind != CODEPLUG_KIND_P25_TRUNK || !codeplug_tag_read(number, &t) || t.kind != ch->kind) {
		return false;
	}
	memset(out, 0, sizeof *out);
	trunk_groups(number, ch, &out->talk_group, &out->follow_all, out->groups, &out->ngroups);
	return true;
}

// Open25 (dev30): a system's control channels (in hunt order: by entry number, the lowest P25_CP_CTL_MAX) and plan rows
// (each identifier's lowest-numbered row), in one walk of the entries. codeplug_sys_entry_next, once per entry, walked
// them all again each time, every walk re-checking the settings area whole: about 70 000 flash reads and 1.4 s of the
// radio task for a system of 38 entries (found on air with dev29, p25.begin_ms; counted on the codeplug, PC side). This
// walk is about 7 000. v: CODEPLUG_SYS_ENTRY_HDR + 24 octets
static uint8_t ctl_key[P25_CP_CTL_MAX];
static uint8_t plan_key[P25_CP_IDEN_MAX];

static void sys_entries(uint8_t system, p25_trunk_cfg_t *out, uint8_t *v)
{
	codeplug_kv_cursor_t c;
	uint16_t k;
	int n;

	codeplug_kv_begin(&c, CODEPLUG_KEY_SYS_CHAN, (uint16_t)(CODEPLUG_KEY_SYS_CHAN + 0xFFu));
	while ((n = codeplug_kv_next(&c, &k, v, (uint16_t)(CODEPLUG_SYS_ENTRY_HDR + 24u))) >= 0) {
		if (n < (int)CODEPLUG_SYS_ENTRY_HDR || v[0] != system) {
			continue;
		}
		uint8_t key = (uint8_t)(k - CODEPLUG_KEY_SYS_CHAN);
		int blen = n - (int)CODEPLUG_SYS_ENTRY_HDR < 24 ? n - (int)CODEPLUG_SYS_ENTRY_HDR : 24;
		const uint8_t *body = &v[CODEPLUG_SYS_ENTRY_HDR];
		if (v[1] == CODEPLUG_ENTRY_CHANNEL && (v[3] & CODEPLUG_ENTRY_CONTROL) != 0) {
			uint8_t i = out->ctl_count;
			while (i > 0 && ctl_key[i - 1u] > key) {
				i--;
			}
			if (i >= P25_CP_CTL_MAX) {
				continue;	// past the lowest P25_CP_CTL_MAX
			}
			uint8_t last = out->ctl_count < P25_CP_CTL_MAX ? out->ctl_count : (uint8_t)(P25_CP_CTL_MAX - 1u);
			memmove(&ctl_key[i + 1u], &ctl_key[i], (size_t)(last - i));
			memmove(&out->ctl_site[i + 1u], &out->ctl_site[i], (size_t)(last - i));
			memmove(&out->ctl[i + 1u], &out->ctl[i], (size_t)(last - i) * sizeof(out->ctl[0]));
			ctl_key[i] = key;
			out->ctl_site[i] = v[2];
			p25_ctl_decode(body, blen, &out->ctl[i]);
			if (out->ctl_count < P25_CP_CTL_MAX) {
				out->ctl_count++;
			}
		} else if (v[1] == CODEPLUG_ENTRY_PLAN && v[2] < P25_CP_IDEN_MAX) {
			uint8_t g = v[2];
			if ((out->iden_set & (1u << g)) == 0 || key < plan_key[g]) {
				out->iden_set |= (uint16_t)(1u << g);
				plan_key[g] = key;
				p25_iden_decode(body, blen, &out->iden[g]);
			}
		}
	}
}

bool p25_trunk_load(uint16_t number, const channel_t *ch, p25_trunk_cfg_t *out)
{
	uint8_t b[24 + CODEPLUG_SYS_HDR];
	codeplug_system_t sy;
	codeplug_tag_t t;
	if (ch->kind != CODEPLUG_KIND_P25_TRUNK || !codeplug_tag_read(number, &t) || t.kind != ch->kind) {
		return false;
	}
	int len = codeplug_system(ch->system, &sy, b, 24);
	if (len < 0 || sy.type != CODEPLUG_SYSTYPE_P25_TRUNK) {
		return false;
	}
	memset(out, 0, sizeof *out);
	p25_tsys_decode(b, len < 24 ? len : 24, &out->sys);
	out->listen_only = (sy.flags & CODEPLUG_SYS_TX) == 0;
	out->unit_id = unit_id(ch, sy.own_id);

	sys_entries(ch->system, out, b);
	trunk_groups(number, ch, &out->talk_group, &out->follow_all, out->groups, &out->ngroups);
	if ((t.flags & P25_TAG_NO_FALLBACK) == 0) {
		bool own = (t.flags & CODEPLUG_TAG_FALLBACK) != 0;
		uint16_t fb = own ? t.fb_chan : sy.fb_chan;
		uint16_t check = own ? t.fb_check : sy.fb_check;
		// the fallback is a plain channel of that name still
		channel_t f;
		if (fb != 0u && codeplug_channel(fb, &f) && f.kind == CODEPLUG_KIND_NONE &&
		    codeplug_name_check(f.name) == check) {
			out->fallback = fb;
		}
	}
	return true;
}
#endif
#endif
