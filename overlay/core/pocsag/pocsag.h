// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
#ifndef POCSAG_H
#define POCSAG_H
#include <stdbool.h>
#include <stdint.h>

#define POCSAG_TEXT_MAX 160
#define POCSAG_SYNC 0x7CD215D8u
#define POCSAG_IDLE 0x7A89C197u

typedef struct {
	uint32_t ric;
	uint8_t function;
	bool truncated;
	char text[POCSAG_TEXT_MAX + 1];
} pocsag_page_t;

typedef struct {
	uint32_t samples, bits, syncs, valid, corrected, invalid, pages, losses, rejected;
	bool locked, inverted;
} pocsag_stats_t;

typedef void (*pocsag_page_fn)(void *ctx, const pocsag_page_t *page);
typedef struct {
	pocsag_stats_t stats;
	pocsag_page_fn ready;
	void *ctx;
	pocsag_page_t page;
	uint32_t shift, rate, baud, phase;
	int32_t low, high;
	uint8_t word_bits, slot, alpha, alpha_bits, length;
	bool addressed, damaged, ended, printable, level, sampled;
} pocsag_t;

bool pocsag_init(pocsag_t *p, uint32_t rate, uint32_t baud, pocsag_page_fn ready, void *ctx);
void pocsag_bit(pocsag_t *p, bool bit);
void pocsag_sample(pocsag_t *p, int16_t sample);
void pocsag_gap(pocsag_t *p);
// Returns corrected bit count, or -1 for an uncorrectable word.
int pocsag_correct(uint32_t *word);
// A bounded alphanumeric page, including preamble and batch sync words.
#define POCSAG_TX_TEXT_MAX 40
#define POCSAG_TX_WORDS_MAX (18 + 2 * 17)
typedef struct {
	uint32_t words[POCSAG_TX_WORDS_MAX];
	uint8_t count;
} pocsag_tx_page_t;

bool pocsag_tx_encode(pocsag_tx_page_t *page, uint32_t ric, const char *text);
#endif
