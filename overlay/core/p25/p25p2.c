// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Open25-DM32 Authors
// P25 Phase 2 outbound bursts (p25p2.h, docs/p25-phase2.md 2). Every convention here was checked against a real
// Phase 2 control channel recording: its I-ISCH words, its unscrambled LCCH (RS and CRC-16), and its scrambled
// FACCH and SACCH (scrambling, RS and CRC-12).
#include "p25p2.h"

#include <string.h>

#include "../fec/rs63.h"

static uint8_t bit_get(const uint8_t *b, uint16_t i)
{
	return (uint8_t)((b[i >> 3] >> (7 - (i & 7))) & 1u);
}

static void bit_put(uint8_t *b, uint16_t i, uint8_t v)
{
	uint8_t m = (uint8_t)(0x80u >> (i & 7));

	b[i >> 3] = (uint8_t)(v ? b[i >> 3] | m : b[i >> 3] & ~m);
}

static uint8_t pop64(uint64_t v)
{
	uint8_t n = 0;

	while (v) {
		v &= v - 1;
		n++;
	}
	return n;
}

// ── ISCH ──
// I-ISCH is a (40,9) code, affine: a base word, one generator per information bit. The low five (count, first,
// location) are the published decoders'; the words above them differ with the slot's place in its pair and are
// taken from the air (a system sends one of these four families)
static const uint64_t isch_base = 0x184229D461ull;
static const uint64_t isch_gen[5] = { 0x0343D8597ull, 0x058CBAA4Eull, 0x09DA3A171ull, 0x9048D9B72ull, 0x20807F7FFull };
static const uint64_t isch_top[4] = { 0, 0x1C0F95C6D6ull, 0xA853F8D3FDull, 0x0CC5B6DAB1ull };

int p25p2_isch(const uint8_t dib[P25P2_ISCH_SYMS], p25p2_isch_t *out)
{
	uint64_t cw = 0;
	uint8_t best = 41, bv = 0;

	for (uint8_t i = 0; i < P25P2_ISCH_SYMS; i++)
		cw = cw << 2 | (dib[i] & 3u);
	memset(out, 0, sizeof(*out));
	uint8_t ds = pop64(cw ^ P25P2_SYNC);
	if (ds <= P25P2_SYNC_MAX_ERRS) {
		out->sync = true;
		return ds;
	}
	for (uint8_t v = 0; v < 32; v++) {
		uint64_t w = isch_base;

		if ((v >> 3) == 3)
			continue;	// location 3: none
		for (uint8_t b = 0; b < 5; b++)
			if (v >> b & 1)
				w ^= isch_gen[b];
		for (uint8_t t = 0; t < 4; t++) {
			uint8_t d = pop64(cw ^ w ^ isch_top[t]);

			if (d < best) {
				best = d;
				bv = v;
			}
		}
	}
	if (best > 7)
		return -1;	// the code's distance is 16: seven corrected at most
	out->count = bv & 3u;
	out->first = (bv >> 2) & 1u;
	out->loc = bv >> 3;
	return best;
}

// ── DUID: (8,4), the four bits then their parity ──
static uint8_t duid_word(uint8_t d)
{
	static const uint8_t par[4] = { 0x7, 0xE, 0xB, 0xD };	// for data bits 1, 2, 4, 8
	uint8_t p = 0;

	for (uint8_t b = 0; b < 4; b++)
		if (d >> b & 1)
			p ^= par[b];
	return (uint8_t)(d << 4 | p);
}

int p25p2_duid(const uint8_t dib[P25P2_SLOT_SYMS], uint8_t *errs)
{
	uint8_t cw = (uint8_t)((dib[20] & 3u) << 6 | (dib[57] & 3u) << 4 | (dib[142] & 3u) << 2 | (dib[179] & 3u));

	for (uint8_t d = 0; d < 16; d++) {
		uint8_t e = pop64((uint64_t)(cw ^ duid_word(d)));

		if (e <= 1) {
			if (errs)
				*errs = e;
			return d;
		}
	}
	return -1;
}

// ── Scrambling: a 44-bit LFSR seeded WACN, system ID, NAC; its top bit out, taps 43, 33, 19, 14, 8, 3 ──
void p25p2_mask(uint8_t mask[P25P2_SF_BITS / 8], uint32_t wacn, uint16_t sysid, uint16_t nac)
{
	uint64_t s = ((uint64_t)(wacn & 0xFFFFFu) << 24) | ((uint64_t)(sysid & 0xFFFu) << 12) | (nac & 0xFFFu);

	for (uint16_t i = 0; i < P25P2_SF_BITS; i++) {
		uint64_t b = (s >> 43) ^ (s >> 33) ^ (s >> 19) ^ (s >> 14) ^ (s >> 8) ^ (s >> 3);

		bit_put(mask, i, (uint8_t)((s >> 43) & 1u));
		s = ((s << 1) | (b & 1u)) & 0xFFFFFFFFFFFull;
	}
}

void p25p2_descramble(uint8_t dib[P25P2_SLOT_SYMS], const uint8_t mask[P25P2_SF_BITS / 8], uint8_t p)
{
	// Slot p's bit i takes sequence bit 360 p + i - 20: the sequence starts inside slot 0's ISCH
	uint16_t b = (uint16_t)(360u * (p % P25P2_SF_SLOTS) + 2u * P25P2_ISCH_SYMS - 20u);

	for (uint8_t k = P25P2_ISCH_SYMS; k < P25P2_SLOT_SYMS; k++, b += 2) {
		if (k == 20 || k == 57 || k == 142 || k == 179)
			continue;	// the DUID goes unscrambled: it says whether the rest is
		dib[k] ^= (uint8_t)(bit_get(mask, b) << 1 | bit_get(mask, (uint16_t)(b + 1)));
	}
}

// ── Voice ──
static const uint8_t voice_at[4] = { 21, 58, 106, 143 };

void p25p2_voice(const uint8_t dib[P25P2_SLOT_SYMS], uint8_t n, uint8_t frame[P25P2_AMBE_BYTES])
{
	const uint8_t *d = dib + voice_at[n & 3];

	for (uint8_t j = 0; j < P25P2_AMBE_BYTES; j++, d += 4)
		frame[j] = (uint8_t)((d[0] & 3u) << 6 | (d[1] & 3u) << 4 | (d[2] & 3u) << 2 | (d[3] & 3u));
}

// ── MAC: RS(63,35) shortened and punctured, then CRC ──
typedef struct {
	uint8_t at, n;
} run_t;

static const run_t facch_runs[4] = { { 21, 36 }, { 58, 31 }, { 110, 32 }, { 143, 36 } };	// 270 bits
static const run_t sacch_runs[3] = { { 21, 36 }, { 58, 84 }, { 143, 36 } };		// 312 bits

bool p25p2_crc12_ok(const uint8_t *bits, uint16_t n)
{
	uint16_t reg = 0, got = 0;

	for (uint16_t i = 0; i < n; i++) {
		uint16_t fb = (uint16_t)(((reg >> 11) & 1u) ^ bit_get(bits, i));

		reg = (uint16_t)((reg << 1) & 0xFFFu);
		if (fb)
			reg ^= 0x897u;	// x^12 + x^11 + x^7 + x^4 + x^2 + x + 1
	}
	for (uint16_t i = 0; i < 12; i++)
		got = (uint16_t)(got << 1 | bit_get(bits, (uint16_t)(n + i)));
	return (reg ^ 0xFFFu) == got;
}

bool p25p2_crc16_ok(const uint8_t *bits, uint16_t n)
{
	uint32_t reg = 0;

	for (uint16_t i = 0; i < n; i++) {
		reg = ((reg << 1) | bit_get(bits, i)) & 0x1FFFFu;
		if (reg & 0x10000u)
			reg = (reg & 0xFFFFu) ^ 0x1021u;	// x^16 + x^12 + x^5 + 1
	}
	return (reg ^ 0xFFFFu) == 0;
}

int p25p2_mac(const uint8_t dib[P25P2_SLOT_SYMS], uint8_t duid, uint8_t pdu[P25P2_MAC_BYTES], uint8_t *len)
{
	bool fast = duid == P25P2_DUID_FACCH || duid == P25P2_DUID_FACCH_U;
	bool lcch = duid == P25P2_DUID_LCCH || duid == P25P2_DUID_LCCH_S;
	const run_t *runs = fast ? facch_runs : sacch_runs;
	uint8_t nruns = fast ? 4 : 3;
	uint8_t first = fast ? 9 : 5;			// shortened: these leading data symbols are zero
	uint8_t punct = fast ? 9 : 6;			// punctured: the last parity symbols, erased
	uint8_t hb[FEC_RS_MAX_N], er[9];
	uint8_t j = first, acc = 0, nb = 0;

	memset(hb, 0, sizeof(hb));
	for (uint8_t r = 0; r < nruns; r++) {
		for (uint8_t k = runs[r].at; k < runs[r].at + runs[r].n; k++) {
			for (int8_t s = 1; s >= 0; s--) {
				acc = (uint8_t)(acc << 1 | ((dib[k] >> s) & 1u));
				if (++nb == 6) {
					hb[j++] = acc;
					acc = nb = 0;
				}
			}
		}
	}
	for (uint8_t e = 0; e < punct; e++)
		er[e] = (uint8_t)(63 - punct + e);
	int rs = fec_rs63_decode(FEC_RS_63_35_29, hb, er, punct);
	if (rs < 0)
		return -1;
	// The data: FACCH 144 bits + CRC-12, SACCH 168 + CRC-12, LCCH 180 with its CRC-16
	uint16_t nbits = fast ? 156 : 180;

	memset(pdu, 0, P25P2_MAC_BYTES);
	for (uint16_t i = 0; i < nbits; i++)
		bit_put(pdu, i, (uint8_t)((hb[first + i / 6] >> (5 - i % 6)) & 1u));
	*len = fast ? 18 : lcch ? 23 : 21;
	bool ok = lcch ? p25p2_crc16_ok(pdu, nbits) : p25p2_crc12_ok(pdu, (uint16_t)(nbits - 12));
	return ok ? rs : -2;
}

void p25p2_ptt(const uint8_t *pdu, p25p2_ptt_t *out)
{
	// Header, MI (9 bytes), algorithm, key, source (3), group (2)
	out->algid = pdu[10];
	out->keyid = (uint16_t)(pdu[11] << 8 | pdu[12]);
	out->src = (uint32_t)pdu[13] << 16 | (uint32_t)pdu[14] << 8 | pdu[15];
	out->group = (uint16_t)(pdu[16] << 8 | pdu[17]);
}
