// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// ITU-R M.584-2 Annex 1. Codewords MSB first; alpha characters LSB first.
#include "pocsag.h"
#include <string.h>

static uint16_t syndrome(uint32_t word)
{
	uint32_t r = word >> 1;
	for (int i = 30; i >= 10; --i)
		if (r & (1u << i))
			r ^= 0x769u << (i - 10);
	return (uint16_t)((r << 1) | (__builtin_popcount(word) & 1));
}

int pocsag_correct(uint32_t *word)
{
	uint16_t s = syndrome(*word);
	if (!s)
		return 0;
	// Compute unit syndromes by recurrence rather than a RAM lookup table.
	uint16_t units[32];
	units[0] = 1;
	uint16_t r = 1;
	for (unsigned i = 1; i < 32; ++i) {
		units[i] = (uint16_t)((r << 1) | 1);
		r <<= 1;
		if (r & 0x400u)
			r ^= 0x769u;
	}
	for (unsigned i = 0; i < 32; ++i) {
		if (units[i] == s) {
			*word ^= 1u << i;
			return 1;
		}
		for (unsigned j = 0; j < i; ++j)
			if ((units[i] ^ units[j]) == s) {
				*word ^= (1u << i) | (1u << j);
				return 2;
			}
	}
	return -1;
}

static void finish(pocsag_t *p)
{
	if (p->addressed && !p->damaged && p->printable) {
		p->page.text[p->length] = '\0';
		++p->stats.pages;
		if (p->ready)
			p->ready(p->ctx, &p->page);
	} else if (p->addressed) {
		++p->stats.rejected;
	}
	p->addressed = false;
}

static void lose(pocsag_t *p)
{
	if (p->stats.locked)
		++p->stats.losses;
	p->stats.locked = false;
	if (p->addressed) ++p->stats.rejected;
	p->addressed = false;
	p->word_bits = 0;
}

void pocsag_gap(pocsag_t *p)
{
	lose(p);
	p->shift = 0;
	p->sampled = false;
}

bool pocsag_init(pocsag_t *p, uint32_t rate, uint32_t baud, pocsag_page_fn ready, void *ctx)
{
	memset(p, 0, sizeof(*p));
	if ((baud != 512 && baud != 1200 && baud != 2400) || rate < baud * 3 || rate > 192000)
		return false;
	p->rate = rate;
	p->baud = baud;
	p->ready = ready;
	p->ctx = ctx;
	return true;
}

static void payload(pocsag_t *p, uint32_t word)
{
	if (!p->addressed || p->damaged || p->ended)
		return;
	for (int i = 30; i >= 11; --i) {
		p->alpha |= ((word >> i) & 1u) << p->alpha_bits;
		if (++p->alpha_bits != 7)
			continue;
		uint8_t c = p->alpha;
		p->alpha = p->alpha_bits = 0;
		if (c == 0 || c == 3 || c == 4) {
			p->ended = true;
			break;
		}
		// The pager is alpha-only. Permit ordinary line formatting, not arbitrary
		// control codes or DEL masquerading as readable text.
		if ((c < 32 && c != 9 && c != 10 && c != 13) || c == 127) {
			p->damaged = true;
			break;
		}
		if (c > 32) p->printable = true;
		if (p->length == POCSAG_TEXT_MAX) {
			p->page.truncated = true;
			continue;
		}
		p->page.text[p->length++] = (c >= 32 && c < 127) ? (char)c : ' ';
	}
}

void pocsag_bit(pocsag_t *p, bool bit)
{
	++p->stats.bits;
	p->shift = (p->shift << 1) | bit;
	if (!p->stats.locked) {
		if (p->shift == POCSAG_SYNC || p->shift == ~POCSAG_SYNC) {
			p->stats.inverted = p->shift != POCSAG_SYNC;
			p->stats.locked = true;
			p->slot = p->word_bits = 0;
			++p->stats.syncs;
		}
		return;
	}
	if (++p->word_bits != 32)
		return;
	p->word_bits = 0;
	uint32_t word = p->stats.inverted ? ~p->shift : p->shift;
	if (p->slot == 16) {
		if (word != POCSAG_SYNC) {
			lose(p);
			return;
		}
		++p->stats.syncs;
		p->slot = 0;
		return;
	}
	uint8_t slot = p->slot++;
	int errors = pocsag_correct(&word);
	if (errors < 0) {
		++p->stats.invalid;
		p->damaged = true;
		return;
	}
	++p->stats.valid;
	if (errors)
		++p->stats.corrected;
	if (word == POCSAG_IDLE) {
		finish(p);
	} else if (!(word & 0x80000000u)) {
		finish(p);
		p->addressed = true;
		// A two-bit repair is valid BCH but less trustworthy for a RIC:
		// an uncorrectable corruption can alias to a different valid address.
		p->damaged = errors > 1;
		p->ended = p->printable = false;
		p->alpha = p->alpha_bits = p->length = 0;
		p->page = (pocsag_page_t){ .ric = ((word >> 13) << 3) | (slot / 2), .function = (word >> 11) & 3 };
	} else {
		payload(p, word);
	}
}

void pocsag_sample(pocsag_t *p, int16_t sample)
{
	++p->stats.samples;
	if (!p->rate)
		return;
	// Track both discriminator levels; shrink old extrema slowly so an impulse or
	// a change in tuning does not leave the slicer permanently outside the signal.
	if (!p->sampled) {
		p->low = p->high = sample;
		p->phase = 0;
		p->level = false;
		p->sampled = true;
	}
	int32_t decay = (p->high - p->low) / 4096 + 1;
	if (sample < p->low)
		p->low = sample;
	else if (sample - p->low > decay)
		p->low += decay;
	if (sample > p->high)
		p->high = sample;
	else if (p->high - sample > decay)
		p->high -= decay;
	bool level = sample > (p->low + p->high) / 2;
	if (level != p->level) {
		// Transition is at a bit boundary, half a sample before the observation.
		p->phase = p->baud / 2;
		p->level = level;
	}
	p->phase += p->baud;
	if (p->phase >= p->rate) {
		p->phase -= p->rate;
	}
	// Emit at the center, not on the transition.
	if (p->phase >= p->rate / 2 && p->phase - p->rate / 2 < p->baud)
		pocsag_bit(p, level);
}

// Add the BCH remainder and even parity to a 21-bit payload.
static uint32_t tx_word(uint32_t data)
{
	uint32_t word = data << 11;
	word |= syndrome(word) & ~1u;
	return word | (__builtin_popcount(word) & 1u);
}

bool pocsag_tx_encode(pocsag_tx_page_t *page, uint32_t ric, const char *text)
{
	page->count = 0;
	uint32_t address = tx_word(((ric >> 3) << 2) | 3u);
	if (ric > 0x1FFFFFu || address == POCSAG_IDLE)
		return false;
	unsigned len = 0;
	bool nonblank = false;
	while (text[len]) {
		if (len == POCSAG_TX_TEXT_MAX || (unsigned char)text[len] < 32u ||
		    (unsigned char)text[len] > 126u)
			return false;
		nonblank |= text[len++] != ' ';
	}
	if (!nonblank)
		return false;

	unsigned at = 0;
	while (at < 18)
		page->words[at++] = 0xAAAAAAAAu;
	unsigned address_slot = (ric & 7u) * 2u;
	unsigned message_bits = (len + 1u) * 7u;
	unsigned bit = 0;
	unsigned slots = address_slot + 1u + (message_bits + 19u) / 20u + 1u;
	for (unsigned slot = 0; slot < (slots + 15u) / 16u * 16u; slot++) {
		if (slot % 16u == 0)
			page->words[at++] = POCSAG_SYNC;
		uint32_t word = POCSAG_IDLE;
		if (slot == address_slot) {
			word = address;
		} else if (slot > address_slot && bit < message_bits) {
			uint32_t data = 1;
			for (unsigned i = 0; i < 20; i++, bit++) {
				unsigned ch = bit / 7u;
				uint8_t value = ch < len ? (uint8_t)text[ch] : ch == len ? 4 : 0;
				data = (data << 1) | ((value >> (bit % 7u)) & 1u);
			}
			word = tx_word(data);
		}
		page->words[at++] = word;
	}
	page->count = (uint8_t)at;
	return true;
}
