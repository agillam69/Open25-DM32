// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Open25-DM32 Authors
// P25 Phase 2 receive (core/p25/p25p2*.c, docs/p25-phase2.md): the codes against bursts recorded off the air, then
// the whole receiver on a synthesized channel (H-DQPSK, an FM discriminator, the tap's 3 kHz low-pass and 8 kHz rate,
// noise, a clock offset) carrying a voice call on one slot.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "p25/p25p2.h"
#include "p25/p25p2_call.h"
#include "p25/p25p2_rx.h"
#include "fec/rs63.h"
#include "dmr/ambe/ambeFec.h"

static int failures, checks;
#define CHECK(c, ...) do { checks++; if (!(c)) { failures++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

// ── Off the air: a Phase 2 control channel (WACN 0x92715, system 0x1F8, color code 0x02C), dibits four a byte ──
#define AIR_WACN	0x92715u
#define AIR_SYSID	0x1F8u
#define AIR_NAC		0x02Cu

static const uint8_t air_lcch[45] = {	// superframe slot 11, DUID 13 (LCCH, not scrambled)
	0x57, 0x5D, 0x57, 0xF7, 0xFF, 0xC7, 0x20, 0x69, 0x03, 0x02, 0x44, 0x43, 0x60, 0xC2, 0x98, 0x3F, 0x28, 0x53, 0x60, 0x80, 0x68, 0x88, 0x88,
	0x88, 0x80, 0x2C, 0x01, 0xF5, 0xB7, 0x49, 0x58, 0xFA, 0x2A, 0x94, 0x51, 0xA1, 0x50, 0x32, 0x24, 0xDB, 0x46, 0xEB, 0x3F, 0x9E, 0x75,
};
static const uint8_t air_lcch_pdu[23] = {
	0x1C, 0x81, 0xA4, 0x0C, 0x09, 0x11, 0x0D, 0x83, 0x0A, 0x83, 0xF2, 0x85, 0x36, 0x08, 0x06, 0x88, 0x88, 0x88, 0x88, 0x02, 0xC0, 0x1F, 0x50,
};
static const uint8_t air_sacch[45] = {	// superframe slot 10, DUID 3 (SACCH, scrambled): MAC_IDLE
	0x57, 0x5D, 0x57, 0xF7, 0xFF, 0x30, 0xA6, 0xBA, 0x42, 0x89, 0x8E, 0x4C, 0x90, 0x30, 0xB1, 0x23, 0x08, 0x9C, 0x88, 0x34, 0x57, 0xAD, 0x43,
	0x73, 0x49, 0x4F, 0xD7, 0xB1, 0xAB, 0xA0, 0xAE, 0xA0, 0xAC, 0x5F, 0x41, 0x68, 0x56, 0xE9, 0x6E, 0x2D, 0xE2, 0xFF, 0xA8, 0xC4, 0x75,
};
static const uint8_t air_facch[45] = {	// superframe slot 1, DUID 9 (FACCH, scrambled): MAC_IDLE
	0x14, 0xB3, 0xA2, 0x8B, 0x47, 0xA3, 0x92, 0xC7, 0xF2, 0xEF, 0x24, 0x5F, 0xBE, 0x01, 0x57, 0xC0, 0xB9, 0x4E, 0x8B, 0x1A, 0x89, 0x08, 0xBF,
	0xD5, 0x5D, 0xDF, 0x5F, 0x55, 0x11, 0x2F, 0xE1, 0x04, 0xBB, 0xD0, 0xA8, 0x89, 0xB5, 0xD8, 0x7F, 0xE4, 0x35, 0x63, 0xEA, 0xC1, 0x42,
};

static void unpack(const uint8_t *p, uint8_t dib[P25P2_SLOT_SYMS])
{
	for (int k = 0; k < P25P2_SLOT_SYMS; k++)
		dib[k] = (uint8_t)((p[k / 4] >> (6 - 2 * (k % 4))) & 3u);
}

static void isch_put(uint8_t *dib, uint64_t cw)
{
	for (int k = 0; k < P25P2_ISCH_SYMS; k++)
		dib[k] = (uint8_t)((cw >> (2 * (P25P2_ISCH_SYMS - 1 - k))) & 3u);
}

// I-ISCH words: the published form's base and generators, and the two words above them this system sends
static uint64_t isch_word(uint8_t v, uint8_t second)
{
	static const uint64_t gen[5] = { 0x0343D8597ull, 0x058CBAA4Eull, 0x09DA3A171ull, 0x9048D9B72ull, 0x20807F7FFull };
	uint64_t w = 0x184229D461ull ^ (second ? 0x0CC5B6DAB1ull : 0xA853F8D3FDull);

	for (int b = 0; b < 5; b++)
		if (v >> b & 1)
			w ^= gen[b];
	return w;
}

static void testCodes(void)
{
	uint8_t dib[P25P2_SLOT_SYMS], pdu[P25P2_MAC_BYTES], len, e;
	p25p2_isch_t is;
	int r;

	// ISCH: the sync, published words, words off the air, and seven bits off
	isch_put(dib, P25P2_SYNC);
	CHECK(p25p2_isch(dib, &is) == 0 && is.sync, "S-ISCH");
	isch_put(dib, P25P2_SYNC ^ 0x8000000801ull);
	CHECK(p25p2_isch(dib, &is) == 3 && is.sync, "S-ISCH, 3 bits off");
	isch_put(dib, 0x18df8a7510ull);	// published: location 0, first, count 0
	CHECK(p25p2_isch(dib, &is) == 0 && !is.sync && is.loc == 0 && is.first && is.count == 0, "published I-ISCH");
	isch_put(dib, 0xb921611979ull);	// off the air: location 1
	CHECK(p25p2_isch(dib, &is) == 0 && !is.sync && is.loc == 1, "air I-ISCH loc 1: %u", is.loc);
	isch_put(dib, 0x16bba57cb8ull);	// off the air: the second of location 2's pair
	CHECK(p25p2_isch(dib, &is) == 0 && !is.sync && is.loc == 2, "air I-ISCH loc 2: %u", is.loc);
	isch_put(dib, isch_word(9, 1) ^ 0x8040201001ull ^ 0x0000000300ull);	// seven bits off
	CHECK(p25p2_isch(dib, &is) == 7 && is.loc == 1 && is.count == 1, "I-ISCH, 7 bits off");
	isch_put(dib, 0x0123456789ull);
	CHECK(p25p2_isch(dib, &is) < 0, "noise is no ISCH");

	// DUID: every value, and one bit off
	for (uint8_t d = 0; d < 16; d++) {
		static const uint8_t par[4] = { 0x7, 0xE, 0xB, 0xD };
		uint8_t p = 0, cw;

		for (int b = 0; b < 4; b++)
			if (d >> b & 1)
				p ^= par[b];
		cw = (uint8_t)(d << 4 | p);
		memset(dib, 0, sizeof(dib));
		dib[20] = cw >> 6;
		dib[57] = (cw >> 4) & 3;
		dib[142] = (cw >> 2) & 3;
		dib[179] = cw & 3;
		CHECK(p25p2_duid(dib, &e) == d && e == 0, "duid %u", d);
		dib[142] ^= 1;
		CHECK(p25p2_duid(dib, &e) == d && e == 1, "duid %u, a bit off", d);
	}

	// The scrambling sequence for the recorded system: it starts with the seed itself
	static uint8_t mask[P25P2_SF_BITS / 8];
	p25p2_mask(mask, AIR_WACN, AIR_SYSID, AIR_NAC);
	uint64_t a = 0, z = 0;
	for (int i = 0; i < 8; i++) {
		a = a << 8 | mask[i];
		z = z << 8 | mask[532 + i];
	}
	CHECK(a == 0x927151F802C7EB85ull && z == 0xE745B920C3E35510ull, "mask %016llx .. %016llx", (unsigned long long)a,
	      (unsigned long long)z);

	// The recorded LCCH: RS and CRC-16
	unpack(air_lcch, dib);
	CHECK(p25p2_duid(dib, &e) == P25P2_DUID_LCCH, "air LCCH duid");
	r = p25p2_mac(dib, P25P2_DUID_LCCH, pdu, &len);
	CHECK(r >= 0 && len == 23 && !memcmp(pdu, air_lcch_pdu, 23), "air LCCH: %d", r);
	// ... with seven of its hex bits broken (five dibits in different symbols, then more): still
	dib[25] ^= 3; dib[60] ^= 1; dib[70] ^= 2; dib[115] ^= 3; dib[150] ^= 1; dib[160] ^= 2; dib[170] ^= 3;
	r = p25p2_mac(dib, P25P2_DUID_LCCH, pdu, &len);
	CHECK(r >= 7 && !memcmp(pdu, air_lcch_pdu, 23), "air LCCH, broken: %d", r);
	// ... and the CRC catches a word the RS code takes for another
	unpack(air_lcch, dib);
	for (int k = 21; k < 21 + 36; k++)
		dib[k] ^= 2;
	CHECK(p25p2_mac(dib, P25P2_DUID_LCCH, pdu, &len) < 0, "air LCCH, too broken");

	// The recorded SACCH and FACCH: descrambled at their slots, RS, CRC-12. Both say MAC_IDLE
	unpack(air_sacch, dib);
	CHECK(p25p2_duid(dib, &e) == P25P2_DUID_SACCH, "air SACCH duid");
	CHECK(p25p2_mac(dib, P25P2_DUID_SACCH, pdu, &len) < 0, "scrambled SACCH does not decode as it is");
	p25p2_descramble(dib, mask, 10);
	r = p25p2_mac(dib, P25P2_DUID_SACCH, pdu, &len);
	CHECK(r >= 0 && len == 21 && p25p2_mac_opcode(pdu) == P25P2_MAC_IDLE && pdu[0] == 0x7C, "air SACCH: %d %02x", r, pdu[0]);
	unpack(air_facch, dib);
	CHECK(p25p2_duid(dib, &e) == P25P2_DUID_FACCH, "air FACCH duid");
	p25p2_descramble(dib, mask, 1);
	r = p25p2_mac(dib, P25P2_DUID_FACCH, pdu, &len);
	CHECK(r >= 0 && len == 18 && p25p2_mac_opcode(pdu) == P25P2_MAC_IDLE, "air FACCH: %d %02x", r, pdu[0]);
	unpack(air_facch, dib);
	p25p2_descramble(dib, mask, 5);	// the wrong slot's bits
	CHECK(p25p2_mac(dib, P25P2_DUID_FACCH, pdu, &len) < 0, "FACCH at the wrong place");

	// Slots to channels: 0 2 4 6 8 11 / 1 3 5 7 9 10
	static const uint8_t ch[12] = { 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 1, 0 };
	for (uint8_t p = 0; p < 12; p++)
		CHECK(p25p2_slot_chan(p) == ch[p], "slot %u channel", p);
}

// ── A synthesized channel ──
#define FS		48000		// the modulator's rate: 8 samples a symbol
#define SPS_TX		8
#define SF_N		12		// superframes sent
#define SYMS		(SF_N * P25P2_SF_SLOTS * P25P2_SLOT_SYMS)
#define NFR		(SF_N * 18)

static uint8_t tx_dib[SYMS];
static uint8_t sent[NFR][P25P2_AMBE_BYTES];
static unsigned nsent;
// Open25 (dev67rw): fades (the signal gone, only noise) over 8 kHz sample ranges, -1 none; each frame's slot end (8 kHz
// samples: a slot is 30 ms, 240 samples); the feed's place, for the frames received after the last fade
static int fade_a[2] = { -1, -1 }, fade_b[2] = { -1, -1 };
static int sent_at[NFR];
static int feed_at;
static void fades(int a0, int b0, int a1, int b1)
{
	fade_a[0] = a0;
	fade_b[0] = b0;
	fade_a[1] = a1;
	fade_b[1] = b1;
}
static int fade_end(void)
{
	return fade_b[1] > fade_b[0] ? fade_b[1] : fade_b[0];
}
static bool faded(int i)
{
	return (i >= fade_a[0] && i < fade_b[0]) || (i >= fade_a[1] && i < fade_b[1]);
}
static uint32_t lcg = 12345;

static uint32_t rnd(void)
{
	lcg = lcg * 1664525u + 1013904223u;
	return lcg >> 8;
}

static double gauss(void)
{
	double u = (rnd() + 1.0) / 16777217.0, v = (rnd() + 1.0) / 16777217.0;

	return sqrt(-2 * log(u)) * cos(2 * M_PI * v);
}

static void duid_put(uint8_t *dib, uint8_t d)
{
	static const uint8_t par[4] = { 0x7, 0xE, 0xB, 0xD };
	uint8_t p = 0;

	for (int b = 0; b < 4; b++)
		if (d >> b & 1)
			p ^= par[b];
	uint8_t cw = (uint8_t)(d << 4 | p);
	dib[20] = cw >> 6;
	dib[57] = (cw >> 4) & 3;
	dib[142] = (cw >> 2) & 3;
	dib[179] = cw & 3;
}

static void bitput(uint8_t *b, int i, int v)
{
	if (v)
		b[i >> 3] |= (uint8_t)(0x80 >> (i & 7));
	else
		b[i >> 3] &= (uint8_t)~(0x80 >> (i & 7));
}

static int bitget(const uint8_t *b, int i)
{
	return (b[i >> 3] >> (7 - (i & 7))) & 1;
}

// A MAC PDU (FACCH: 18 bytes, SACCH: 21) into its burst: CRC-12, RS(63,35) shortened and punctured
static void mac_put(uint8_t *dib, bool fast, const uint8_t *payload)
{
	static const struct { uint8_t at, n; } fr[4] = { { 21, 36 }, { 58, 31 }, { 110, 32 }, { 143, 36 } },
					       sr[3] = { { 21, 36 }, { 58, 84 }, { 143, 36 } };
	int nb = fast ? 144 : 168, first = fast ? 9 : 5, nsym = fast ? 45 : 52;
	uint8_t bits[24] = { 0 }, cw[63] = { 0 };
	uint16_t reg = 0;

	memcpy(bits, payload, (size_t)nb / 8);
	for (int i = 0; i < nb; i++) {
		int fb = ((reg >> 11) & 1) ^ bitget(bits, i);

		reg = (uint16_t)((reg << 1) & 0xFFF);
		if (fb)
			reg ^= 0x897;
	}
	reg ^= 0xFFF;
	for (int i = 0; i < 12; i++)
		bitput(bits, nb + i, (reg >> (11 - i)) & 1);
	for (int s = 0; s < (nb + 12) / 6; s++) {
		uint8_t v = 0;

		for (int i = 0; i < 6; i++)
			v = (uint8_t)(v << 1 | bitget(bits, s * 6 + i));
		cw[first + s] = v;
	}
	fec_rs63_encode(FEC_RS_63_35_29, cw);
	int j = first, nbit = 0;
	uint8_t hb = cw[j];
	for (int r = 0; r < (fast ? 4 : 3); r++) {
		int at = fast ? fr[r].at : sr[r].at, n = fast ? fr[r].n : sr[r].n;

		for (int k = at; k < at + n; k++) {
			dib[k] = (uint8_t)(((hb >> (5 - nbit)) & 1) << 1 | ((hb >> (4 - nbit)) & 1));
			nbit += 2;
			if (nbit == 6) {
				nbit = 0;
				hb = ++j < first + nsym ? cw[j] : 0;
			}
		}
	}
}

static void mac_simple(uint8_t *dib, bool fast, uint8_t op)
{
	uint8_t p[21] = { 0 };

	p[0] = (uint8_t)(op << 5 | 1 << 2);
	if (op == P25P2_MAC_PTT) {
		p[10] = P25P2_ALG_CLEAR;
		p[13] = 0x01; p[14] = 0x02; p[15] = 0x03;	// source 0x010203
		p[16] = 0x01; p[17] = 0x2C;			// group 300
	}
	mac_put(dib, fast, p);
}

// The superframes: slot pos of superframe sf. Channel 0 carries a call in superframes 3-9 (MAC_PTT, voice, then
// MAC_END_PTT), else MAC_IDLE; channel 1 is idle throughout
static void build(uint32_t wacn, uint16_t sysid, uint16_t nac)
{
	static uint8_t mask[P25P2_SF_BITS / 8];

	p25p2_mask(mask, wacn, sysid, nac);
	nsent = 0;
	for (int sf = 0; sf < SF_N; sf++) {
		for (uint8_t pos = 0; pos < 12; pos++) {
			uint8_t *d = &tx_dib[(sf * 12 + pos) * P25P2_SLOT_SYMS];
			bool call = sf >= 3 && sf <= 9 && p25p2_slot_chan(pos) == 0;

			for (int k = 0; k < P25P2_SLOT_SYMS; k++)
				d[k] = (uint8_t)(rnd() & 3);
			if ((pos & 3) >= 2)
				isch_put(d, P25P2_SYNC);
			else
				isch_put(d, isch_word((uint8_t)((pos / 4) << 3 | (sf & 3)), pos & 1));
			if (pos == 10 || pos == 11) {
				duid_put(d, P25P2_DUID_SACCH);
				mac_simple(d, false, call ? P25P2_MAC_ACTIVE : P25P2_MAC_IDLE);
			} else if (call && sf == 3 && pos == 0) {
				duid_put(d, P25P2_DUID_FACCH);
				mac_simple(d, true, P25P2_MAC_PTT);
			} else if (call && sf == 9 && pos == 0) {
				duid_put(d, P25P2_DUID_FACCH);
				mac_simple(d, true, P25P2_MAC_END_PTT);
			} else if (call && !(sf == 9)) {
				bool two = pos == 8;

				duid_put(d, two ? P25P2_DUID_2V : P25P2_DUID_4V);
				for (int n = 0; n < (two ? 2 : 4); n++) {
					static const uint8_t at[4] = { 21, 58, 106, 143 };

					uint8_t par[AMBE_PARAM_BITS];

					for (int j = 0; j < AMBE_PARAM_BITS; j++)
						par[j] = (uint8_t)(rnd() & 1);
					ambeFecEncode(par, sent[nsent]);
					sent_at[nsent] = (sf * 12 + pos + 1) * 240;
					for (int k = 0; k < 36; k++)
						d[at[n] + k] = (sent[nsent][k / 4] >> (6 - 2 * (k % 4))) & 3;
					nsent++;
				}
			} else {
				duid_put(d, P25P2_DUID_FACCH);
				mac_simple(d, true, P25P2_MAC_IDLE);
			}
			p25p2_descramble(d, mask, pos);	// the same XOR scrambles
		}
	}
}

// H-DQPSK -> discriminator (Hz) at FS -> 3 kHz low-pass -> 8 kHz with a clock offset -> int16 with noise. The pulse
// is the raised cosine (alpha 0.2) a root-raised-cosine transmitter and a matched receive filter make together
static double ph_buf[SYMS * SPS_TX + 200];
static int16_t tap[SYMS * 2];
static int ntap;

static void modulate(double ppm, double snr_db, double lp_hz)
{
	static double ire[SYMS * SPS_TX + 200], iim[SYMS * SPS_TX + 200];
	double h[SPS_TX * 12 + 1], hs = 0, phase = 0;
	int nh = SPS_TX * 12 + 1, n = SYMS * SPS_TX + 200;

	for (int i = 0; i < nh; i++) {
		double t = (i - nh / 2) / (double)SPS_TX, a = 0.2, v;

		if (fabs(t) < 1e-9)
			v = 1;
		else if (fabs(fabs(t) - 1 / (2 * a)) < 1e-9)
			v = M_PI / 4 * sin(M_PI / (2 * a)) / (M_PI / (2 * a));
		else
			v = sin(M_PI * t) / (M_PI * t) * cos(M_PI * a * t) / (1 - 4 * a * a * t * t);
		h[i] = v;
		hs += v;
	}
	memset(ire, 0, sizeof(ire));
	memset(iim, 0, sizeof(iim));
	for (int k = 0; k < SYMS; k++) {
		static const int lev[4] = { 1, 3, -1, -3 };

		phase += lev[tx_dib[k]] * M_PI / 4;
		for (int i = 0; i < nh; i++) {
			int at = k * SPS_TX + i;

			if (at < n) {
				ire[at] += cos(phase) * h[i] / hs;
				iim[at] += sin(phase) * h[i] / hs;
			}
		}
	}
	// The discriminator, then the low-pass (two Butterworth biquads)
	ph_buf[0] = 0;
	for (int i = 1; i < n; i++) {
		double re = ire[i] * ire[i - 1] + iim[i] * iim[i - 1], im = iim[i] * ire[i - 1] - ire[i] * iim[i - 1];

		ph_buf[i] = atan2(im, re) * FS / (2 * M_PI);
	}
	double K = tan(M_PI * lp_hz / FS);
	for (int s = 0; s < 2; s++) {
		double q = 1 / (2 * sin(M_PI * (2 * s + 1) / 8)), nn = 1 / (1 + K / q + K * K);
		double b0 = K * K * nn, b1 = 2 * b0, b2 = b0, a1 = 2 * (K * K - 1) * nn, a2 = (1 - K / q + K * K) * nn;
		double x1 = 0, x2 = 0, y1 = 0, y2 = 0;

		for (int i = 0; i < n; i++) {
			double v = b0 * ph_buf[i] + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2;

			x2 = x1; x1 = ph_buf[i]; y2 = y1; y1 = v; ph_buf[i] = v;
		}
	}
	// 8 kHz, the radio's clock off by ppm; 1 kHz = 3000 counts; noise against the signal's RMS
	double step = (FS / 8000.0) * (1 + ppm * 1e-6), rms = 0;
	ntap = 0;
	for (double t = 0; t + 1 < n && ntap < (int)(sizeof(tap) / sizeof(tap[0])); t += step) {
		int i = (int)t;
		double f = t - i, v = ph_buf[i] * (1 - f) + ph_buf[i + 1] * f;

		ph_buf[ntap] = v * 3.0;	// (reused: the samples before noise)
		rms += ph_buf[ntap] * ph_buf[ntap];
		ntap++;
	}
	rms = sqrt(rms / ntap);
	for (int i = 0; i < ntap; i++) {
		double nz = snr_db < 90 ? gauss() * rms / pow(10, snr_db / 20) : 0;
		// A fade: the carrier gone, the discriminator's noise up (as an FM receiver's is without a signal)
		double v = faded(i) ? ph_buf[i] * 0.03 + gauss() * rms * 0.7 : ph_buf[i] + nz;

		tap[i] = (int16_t)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
	}
}

static struct {
	uint8_t got[NFR * 2][P25P2_AMBE_BYTES];
	unsigned ngot, ptt, end, slots, known, lost;
	unsigned after;		// frames received after the last fade
	uint8_t pos_seen[12];
	int pos_err;
	int last_pos;
} rig;
static p25p2_call_t call;

static void h_voice(const uint8_t frame[P25P2_AMBE_BYTES], void *ctx)
{
	(void)ctx;
	if (rig.ngot < NFR * 2)
		memcpy(rig.got[rig.ngot], frame, P25P2_AMBE_BYTES);
	rig.ngot++;
	if (fade_end() >= 0 && feed_at >= fade_end())
		rig.after++;
}

static void h_mac(const uint8_t *pdu, uint8_t len, void *ctx)
{
	(void)ctx;
	(void)len;
	if (p25p2_mac_opcode(pdu) == P25P2_MAC_PTT) {
		p25p2_ptt_t p;

		p25p2_ptt(pdu, &p);
		if (p.src == 0x010203 && p.group == 300 && p.algid == P25P2_ALG_CLEAR)
			rig.ptt++;
	}
	if (p25p2_mac_opcode(pdu) == P25P2_MAC_END_PTT)
		rig.end++;
}

static void h_slot(const uint8_t dib[P25P2_SLOT_SYMS], uint8_t pos, int8_t isch_errs, void *ctx)
{
	(void)ctx;
	(void)isch_errs;
	rig.slots++;
	if (pos != P25P2_RX_POS_NONE) {
		rig.known++;
		if (rig.last_pos >= 0 && pos != (rig.last_pos + 1) % 12)
			rig.pos_err++;
		rig.last_pos = pos;
	} else {
		rig.last_pos = -1;
	}
	p25p2_call_slot(&call, dib, pos, isch_errs);
}

static void h_lost(void *ctx)
{
	(void)ctx;
	rig.lost++;
}

static const p25p2_rx_hooks_t rx_hooks = { h_slot, h_lost, NULL };
static const p25p2_call_hooks_t call_hooks = { h_voice, h_mac, NULL };

// Runs the channel through the receiver; returns the voice frames that differ from those sent
static unsigned raw_bad, last_shifts;

static unsigned run(const char *what, double ppm, double snr_db, double lp_hz, unsigned chunk)
{
	static p25p2_rx_t rx;
	unsigned bad = 0;

	memset(&rig, 0, sizeof(rig));
	rig.last_pos = -1;
	modulate(ppm, snr_db, lp_hz);
	p25p2_rx_init(&rx, &rx_hooks);
	p25p2_call_init(&call, &call_hooks, 0, 0xBEE00, 0x356, 0x3A5);
	for (int i = 0; i < ntap; i += (int)chunk) {
		feed_at = i;
		p25p2_rx_feed(&rx, &tap[i], (uint16_t)(ntap - i < (int)chunk ? ntap - i : (int)chunk));
	}
	raw_bad = 0;
	last_shifts = rx.st.shifts;
	// Frames in order; a lost burst (a DUID not read) skips its frames, so a received frame is matched against the
	// next few sent (by its slot's place: 4V and 2V frames come in their bursts' order)
	for (unsigned i = 0, k = 0; i < rig.ngot && k < nsent; i++, k++) {
		uint8_t a[AMBE_PARAM_BITS], b[AMBE_PARAM_BITS];

		for (unsigned skip = 1; skip <= 40 && k + skip < nsent && memcmp(rig.got[i], sent[k], P25P2_AMBE_BYTES) != 0; skip++)
			if (memcmp(rig.got[i], sent[k + skip], P25P2_AMBE_BYTES) == 0) {
				bad += skip;	// those sent and never received
				k += skip;
				break;
			}
		raw_bad += memcmp(rig.got[i], sent[k], P25P2_AMBE_BYTES) != 0;
		ambeFecDecode(sent[k], a, NULL);
		ambeFecDecode(rig.got[i], b, NULL);
		bad += memcmp(a, b, AMBE_PARAM_BITS) != 0;
	}
	printf("%-28s frames %u/%u raw %u bad %u, slots %u known %u pos_err %d, syncs %u lost %u shifts %u isch_bad %u, mac ok %u rs %u crc %u\n",
	       what, rig.ngot, nsent, raw_bad, bad, rig.slots, rig.known, rig.pos_err, (unsigned)rx.st.syncs, (unsigned)rx.st.lost,
	       (unsigned)rx.st.shifts, (unsigned)rx.st.isch_bad, (unsigned)call.st.mac_ok, (unsigned)call.st.mac_rs,
	       (unsigned)call.st.mac_crc);
	return bad;
}

// The synthetic channel has a floor of its own: an FM discriminator on pi/4-DQPSK slips where a 3pi/4 step passes
// near zero amplitude, about one symbol in 300 here whatever the noise or timing (an ideal 48 kHz discriminator does the
// same). A real Phase 2 recording through the same receiver (docs/p25-phase2.md 1) shows none. So the checks here are
// on the receiver's own work: every frame and MAC message through, the timing followed, no lock lost; and the voice
// after the AMBE+2 FEC within that floor (FLOOR: one frame in FLOOR may differ)
#define FLOOR	6

static void testChannel(void)
{
	unsigned bad;

	build(0xBEE00, 0x356, 0x3A5);
	CHECK(nsent == 3 * 4 + 2 + 5 * 18, "frames sent: %u", nsent);	// superframe 3 opens with MAC_PTT
	bad = run("clean", 0, 99, 3000, 256);
	CHECK(rig.ngot == nsent && bad * FLOOR <= nsent && rig.ptt == 1 && rig.end == 1 && rig.lost == 0 && rig.pos_err == 0,
	      "clean: %u of %u, bad %u, ptt %u end %u", rig.ngot, nsent, bad, rig.ptt, rig.end);
	CHECK(rig.known + 8 >= rig.slots && rig.slots >= SF_N * 12 - 6 && last_shifts == 0,
	      "clean: places known %u of %u, shifts %u", rig.known, rig.slots, last_shifts);
	// The radio's clock 40 ppm off, 20 dB: the timing moves, the call still comes through
	bad = run("40 ppm, 20 dB", 40, 20, 3000, 200);
	CHECK(rig.ngot == nsent && bad * FLOOR <= nsent && rig.ptt == 1 && rig.end == 1 && rig.lost == 0,
	      "40 ppm 20 dB: %u of %u, bad %u, ptt %u end %u lost %u", rig.ngot, nsent, bad, rig.ptt, rig.end, rig.lost);
	bad = run("-60 ppm, 25 dB, 2.7 kHz", -60, 25, 2700, 61);
	CHECK(rig.ngot == nsent && bad * FLOOR <= nsent && rig.end == 1 && rig.lost == 0,
	      "-60 ppm 2.7 kHz: %u of %u, bad %u", rig.ngot, nsent, bad);
	// 300 ppm: the sampling point has to move several times in the call (a long call at a few ppm does the same)
	bad = run("100 ppm, 25 dB", 100, 25, 3000, 256);
	CHECK(rig.ngot == nsent && bad * FLOOR <= nsent && rig.end == 1 && rig.lost == 0 && last_shifts >= 4,
	      "100 ppm: %u of %u, bad %u, shifts %u", rig.ngot, nsent, bad, last_shifts);
	bad = run("-100 ppm, 25 dB", -100, 25, 3000, 256);
	CHECK(rig.ngot == nsent && bad * FLOOR <= nsent && rig.end == 1 && rig.lost == 0 && last_shifts >= 4,
	      "-100 ppm: %u of %u, bad %u, shifts %u", rig.ngot, nsent, bad, last_shifts);
	bad = run("300 ppm, 25 dB", 300, 25, 3000, 256);
	CHECK(rig.ngot == nsent && rig.lost == 0 && bad * FLOOR <= nsent && last_shifts >= 12, "300 ppm: lost %u bad %u shifts %u", rig.lost, bad,
	      last_shifts);
	// Another system's scrambling: no voice comes out of it as voice of ours (the MAC fails its checks)
	build(0x12345, 0x678, 0x9AB);
	bad = run("another system's seed", 0, 99, 3000, 256);
	CHECK(rig.ptt == 0 && rig.end == 0 && call.st.mac_ok == 0, "wrong seed: ptt %u end %u mac %u", rig.ptt, rig.end,
	      (unsigned)call.st.mac_ok);
}

// Open25 (dev67rw): weak signals and fades. Reported, and checked against what the receiver must do at least: at 12 dB
// most of the call through; after a fade the call picks up again within a superframe or so (sent_after: the frames sent
// after the last fade; a few are lost while the receiver finds the signal again)
static unsigned sent_after(void)
{
	unsigned n = 0;

	for (unsigned k = 0; k < nsent; k++)
		n += sent_at[k] >= fade_end() + 120;	// (frames out at their slot's end: half a slot late, at most)
	return n;
}

static void testWeak(void)
{
	unsigned bad;

	build(0xBEE00, 0x356, 0x3A5);
	fades(-1, -1, -1, -1);
	bad = run("weak: 15 dB, 20 ppm", 20, 15, 3000, 256);
	CHECK(rig.ngot == nsent && rig.lost == 0 && rig.end == 1, "15 dB: %u of %u, lost %u", rig.ngot, nsent, rig.lost);
	bad = run("weak: 12 dB, 20 ppm", 20, 12, 3000, 256);
	// (no junk: a guessed burst is played only when its frames read as voice)
	CHECK(rig.ngot <= nsent && rig.ngot + 8 >= nsent && rig.lost == 0, "12 dB: %u of %u, lost %u", rig.ngot, nsent,
	      rig.lost);
	bad = run("weak: 10 dB, 20 ppm", 20, 10, 3000, 256);
	CHECK(rig.ngot <= nsent && rig.lost == 0, "10 dB: the lock held (%u of %u, lost %u)", rig.ngot, nsent, rig.lost);
	fades(14400, 16800, -1, -1);
	bad = run("weak: 18 dB, 300 ms fade", 20, 18, 3000, 256);
	printf("  after the fade: %u of %u frames, bad %u (frames lost in the fade count bad)\n", rig.after, sent_after(),
	       bad);
	CHECK(rig.after + 4 >= sent_after() && rig.lost == 0 && rig.end == 1, "300 ms fade: after %u of %u, lost %u",
	      rig.after, sent_after(), rig.lost);
	fades(12000, 13200, 16000, 19200);
	bad = run("weak: 18 dB, 150 + 400 ms fades", 20, 18, 3000, 256);
	printf("  after the fades: %u of %u frames, bad %u (frames lost in the fades count bad)\n", rig.after, sent_after(),
	       bad);
	CHECK(rig.after + 4 >= sent_after() && rig.end == 1, "150 + 400 ms fades: after %u of %u", rig.after, sent_after());
	fades(-1, -1, -1, -1);
}

static void testNoise(void)
{
	static p25p2_rx_t rx;

	memset(&rig, 0, sizeof(rig));
	p25p2_rx_init(&rx, &rx_hooks);
	p25p2_call_init(&call, &call_hooks, 0, 0xBEE00, 0x356, 0x3A5);
	for (int i = 0; i < 8000 * 5; i += 200) {
		int16_t b[200];

		for (int k = 0; k < 200; k++)
			b[k] = (int16_t)(gauss() * 3000);
		p25p2_rx_feed(&rx, b, 200);
	}
	CHECK(rig.ngot == 0 && call.st.mac_ok == 0, "noise: frames %u mac %u", rig.ngot, (unsigned)call.st.mac_ok);
}

int main(void)
{
	testCodes();
	testChannel();
	testWeak();
	testNoise();
	printf("p25p2Test: %d checks, %d failures\n", checks, failures);
	return failures ? 1 : 0;
}
