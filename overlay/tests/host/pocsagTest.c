// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
#include "pocsag/pocsag.h"
#include "pocsag/pager.h"
#include "pocsag/pager_alias.h"
#include "pocsag/pager_alias_bank.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static pocsag_t rx;
static unsigned pages;
static pocsag_page_t last;
static uint32_t clock_phase;
static bool invert, samples, capture;
static int16_t captured[100000];
static unsigned captured_n, captured_pos;
static bool tap_active;
static bool tap_start(void) { tap_active = true; return true; }
static void tap_stop(void) { tap_active = false; }
static uint16_t tap_read(int16_t *buf, uint16_t max)
{
	unsigned n = captured_n - captured_pos;
	if (n > max) n = max;
	memcpy(buf, captured + captured_pos, n * sizeof *buf);
	captured_pos += n;
	return (uint16_t)n;
}
static uint32_t tap_time(void) { return captured_pos * 125u; }
static const hal_baseband_t tap = { .rx_rate_hz = 8000, .rx_channels = 1, .rx_start = tap_start,
	.rx_stop = tap_stop, .rx_read = tap_read, .rx_time_us = tap_time };
static void ready(void *ctx, const pocsag_page_t *page)
{
	(void)ctx;
	last = *page;
	++pages;
}

// Independent encoder for generated test vectors: systematic BCH polynomial division.
static uint32_t encode(uint32_t data)
{
	uint32_t r = data << 10;
	for (int i = 30; i >= 10; --i)
		if (r & (1u << i))
			r ^= 0x769u << (i - 10);
	uint32_t word = (data << 11) | (r << 1);
	return word | (__builtin_popcount(word) & 1);
}

static void bit(bool b)
{
	b ^= invert;
	if (!samples) {
		pocsag_bit(&rx, b);
		return;
	}
	clock_phase += rx.rate;
	while (clock_phase >= rx.baud) {
		clock_phase -= rx.baud;
		if (capture) {
			assert(captured_n < sizeof captured / sizeof captured[0]);
			captured[captured_n++] = b ? 2200 : -800;
		} else pocsag_sample(&rx, b ? 2200 : -800);
	}
}

static void word(uint32_t w)
{
	for (int i = 31; i >= 0; --i)
		bit((w >> i) & 1);
}

static void start(unsigned baud, bool inverted, bool pcm)
{
	assert(pocsag_init(&rx, 8000, baud, ready, NULL));
	pages = clock_phase = 0;
	invert = inverted;
	samples = pcm;
	for (unsigned i = 0; i < 18; ++i)
		word(0xAAAAAAAAu);
	word(POCSAG_SYNC);
}

static void page(unsigned frame, unsigned fn, unsigned damage)
{
	const char message[] = "HELLO PAGER";
	unsigned slot = 0;
	while (slot < frame * 2 + 1) {
		word(POCSAG_IDLE);
		++slot;
	}
	word(encode((123456u << 2) | fn));
	++slot;
	unsigned bitnum = 0;
	while (bitnum < sizeof(message) * 7) {
		uint32_t data = 0;
		for (unsigned j = 0; j < 20; ++j, ++bitnum) {
			bool b = bitnum < sizeof(message) * 7 && ((message[bitnum / 7] >> (bitnum % 7)) & 1);
			data = (data << 1) | b;
		}
		if (slot == 16) {
			word(POCSAG_SYNC);
			slot = 0;
		}
		word(encode(0x100000u | data) ^ damage);
		++slot;
	}
	if (slot == 16) {
		word(POCSAG_SYNC);
		slot = 0;
	}
	while (slot++ < 16)
		word(POCSAG_IDLE);
}

// One address plus two 7-bit characters and padding in a single data word.
static void short_page(uint32_t ric, unsigned address_errors, uint8_t a, uint8_t b, bool body)
{
	word(encode((ric >> 3) << 2) ^ address_errors);
	if (body) {
		uint32_t data = 0;
		for (unsigned i = 0; i < 20; ++i)
			data = (data << 1) | (i < 7 ? (a >> i) & 1u : i < 14 ? (b >> (i - 7)) & 1u : 0u);
		word(encode(0x100000u | data));
	}
	word(POCSAG_IDLE);
}
static void validation_test(void)
{
	start(1200, false, false);
	short_page(0, 0, 0, 0, false);
	assert(!pages && rx.stats.rejected == 1);
	start(1200, false, false);
	short_page(8, 0, ' ', ' ', true);
	assert(!pages && rx.stats.rejected == 1);
	start(1200, false, false);
	short_page(8, 0, 'A', 1, true);
	assert(!pages && rx.stats.rejected == 1);
	start(1200, false, false);
	short_page(8, 3, 'O', 'K', true);
	assert(!pages && rx.stats.rejected == 1 && rx.stats.corrected == 1);
	start(1200, false, false);
	short_page(8, 1, 'O', 'K', true);
	assert(pages == 1 && last.ric == 8 && !strcmp(last.text, "OK"));
	start(1200, false, false);
	short_page(0, 0, 'X', 3, true);
	assert(pages == 1 && last.ric == 0 && !strcmp(last.text, "X"));
	start(1200, false, false);
	for (unsigned i = 0; i < 14; ++i) word(POCSAG_IDLE);
	word(encode(0x3ffffu << 2));
	word(encode(0x100000u | (1u << 19) | (1u << 13))); // ASCII A then NUL
	word(POCSAG_SYNC);
	word(POCSAG_IDLE);
	assert(pages == 1 && last.ric == 0x1fffff && !strcmp(last.text, "A"));
}

static void service_test(void)
{
	capture = true;
	captured_pos = captured_n = 0;
	start(1200, true, true);
	for (unsigned i = 0; i <= PAGER_INBOX; ++i) {
		if (i != 0) word(POCSAG_SYNC);
		page(0, 3, 0);
	}
	assert(pager_start(&tap, PAGER_DEFAULT_HZ, 1200));
	unsigned alerts = 0;
	while (captured_pos < captured_n)
		alerts += pager_poll();
	const pager_view_t *v = pager_view();
	assert(alerts == PAGER_INBOX + 1 && v->status.stats.pages == PAGER_INBOX + 1 &&
	       v->status.unread_replaced == 1 && v->status.count == PAGER_INBOX && v->status.unread == PAGER_INBOX);
	assert(v->messages[0].id != 1 && v->messages[0].unread && v->messages[1].unread);
	assert(v->messages[0].id != v->messages[1].id && !strcmp(v->messages[0].page.text, v->messages[1].page.text));
	assert(!pager_poll()); // polling completed data does not enqueue or alert again
	uint16_t id = v->messages[0].id;
	pager_ack(id);
	assert(!v->messages[0].unread && v->messages[1].unread && v->status.active);
	word(POCSAG_SYNC);
	page(0, 3, 0);
	while (captured_pos < captured_n)
		(void)pager_poll();
	assert(v->status.count == PAGER_INBOX && v->status.unread == PAGER_INBOX &&
	       v->status.unread_replaced == 1 && v->messages[0].id != id && v->messages[PAGER_INBOX - 1].unread);
	// A newer acknowledged page is retained; eviction is strictly oldest-first.
	uint16_t newer = v->messages[1].id;
	pager_ack(newer);
	word(POCSAG_SYNC);
	page(0, 3, 0);
	while (captured_pos < captured_n) (void)pager_poll();
	assert(v->status.unread == PAGER_INBOX - 1 && v->status.unread_replaced == 2 &&
	       v->messages[0].id == newer && !v->messages[0].unread);
	pager_ack(0);
	assert(v->status.unread == 0 && v->status.count == PAGER_INBOX && v->status.active);
	pager_stop();
	assert(!tap_active && !v->status.active && v->status.count == PAGER_INBOX);
	assert(pager_start(&tap, PAGER_DEFAULT_HZ, 1200));
	uint16_t last_id = v->status.last_id;
	pager_delete_all();
	assert(v->status.active && tap_active && !v->status.count && !v->status.unread && v->status.last_id == last_id);
	start(1200, true, true);
	page(0, 3, 0);
	while (captured_pos < captured_n) (void)pager_poll();
	assert(v->status.count == 1 && v->status.unread == 1 && v->messages[0].id != last_id);
	pager_stop();
	capture = false;
}

static uint8_t alias_flash[PAGER_BANK_SIZE];
static bool alias_read(uint32_t addr, void *buf, uint32_t len)
{
	if (addr > sizeof alias_flash || len > sizeof alias_flash - addr) return false;
	memcpy(buf, alias_flash + addr, len);
	return true;
}
static uint32_t alias_crc(uint32_t crc, const void *buf, uint32_t len)
{
	const uint8_t *p = buf;
	crc = ~crc;
	while (len--) {
		crc ^= *p++;
		for (unsigned i = 0; i < 8; ++i) crc = (crc >> 1) ^ ((crc & 1) ? 0xedb88320u : 0);
	}
	return ~crc;
}
static void bank_test(void)
{
	memset(alias_flash, 0, sizeof alias_flash);
	memcpy(alias_flash, "PGA2", 4);
	alias_flash[4] = 1;
	alias_flash[8] = PAGER_BANK_COUNT & 255;
	alias_flash[9] = PAGER_BANK_COUNT >> 8;
	alias_flash[10] = PAGER_BANK_RECORD;
	for (unsigned i = 0; i < PAGER_BANK_COUNT; ++i) {
		uint8_t *r = alias_flash + PAGER_BANK_HEADER + i * PAGER_BANK_RECORD;
		r[0] = i & 255; r[1] = i >> 8; r[3] = 1; r[4] = 1; r[5] = 'A'; r[6] = 'B';
	}
	uint32_t crc = alias_crc(alias_crc(0, alias_flash, 12), alias_flash + 16, PAGER_BANK_COUNT * PAGER_BANK_RECORD);
	for (unsigned i = 0; i < 4; ++i) alias_flash[12 + i] = (uint8_t)(crc >> (8 * i));
	pager_alias_bank_t bank;
	char out[PAGER_ALIAS_LABEL];
	assert(pager_bank_open(alias_read, alias_crc, 0, &bank) && bank.count == 2000);
	assert(pager_bank_lookup(alias_read, &bank, 0, out) && !strcmp(out, "A / B"));
	assert(pager_bank_lookup(alias_read, &bank, 1999, out));
	assert(!pager_bank_lookup(alias_read, &bank, 2000, out));
	alias_flash[2] = 'W';
	assert(!pager_bank_open(alias_read, alias_crc, 0, &bank));
	alias_flash[2] = 'A';
	alias_flash[20] ^= 1;
	assert(!pager_bank_open(alias_read, alias_crc, 0, &bank));
}

static void test_tx_encoder(void)
{
	pocsag_tx_page_t page;
	assert(pocsag_tx_encode(&page, 1234567, "TEST"));
	assert(page.count == 52);
	assert(page.words[0] == 0xAAAAAAAAu);
	assert(page.words[18] == POCSAG_SYNC);
	assert(page.words[33] == 0x4B5A1A25u);
	assert(page.words[34] == 0x95A393FCu);
	assert(page.words[35] == POCSAG_SYNC);
	assert(page.words[36] == 0xCA90047Cu);
	assert(page.words[37] == POCSAG_IDLE);
	for (unsigned i = 18; i < page.count; i++) {
		if (i == 18 || i == 35)
			continue;
		uint32_t word = page.words[i];
		assert(pocsag_correct(&word) == 0);
	}
	assert(!pocsag_tx_encode(&page, 1u << 21, "TEST"));
	assert(!pocsag_tx_encode(&page, 7, " "));
	assert(!pocsag_tx_encode(&page, 7, "\n"));
	assert(pocsag_tx_encode(&page, 7, "1234567890123456789012345678901234567890"));
	assert(page.count == POCSAG_TX_WORDS_MAX);
	assert(!pocsag_tx_encode(&page, 7, "12345678901234567890123456789012345678901"));
}

int main(void)
{
	test_tx_encoder();
	bank_test();
	validation_test();
	uint32_t idle = POCSAG_IDLE;
	assert(pocsag_correct(&idle) == 0);
	assert(!pocsag_init(&rx, 8000, 600, ready, NULL));
	assert(!pocsag_init(&rx, 4000, 2400, ready, NULL));
	uint32_t original = encode(0x123456);
	for (unsigned i = 0; i < 32; ++i) {
		uint32_t w = original ^ (1u << i);
		assert(pocsag_correct(&w) == 1 && w == original);
		for (unsigned j = 0; j < i; ++j) {
			w = original ^ (1u << i) ^ (1u << j);
			assert(pocsag_correct(&w) == 2 && w == original);
		}
	}
	for (unsigned baud = 0; baud < 3; ++baud)
		for (unsigned polarity = 0; polarity < 2; ++polarity)
			for (unsigned frame = 0; frame < 8; ++frame) {
				start((unsigned[]){512, 1200, 2400}[baud], polarity, true);
				page(frame, frame % 4, 3);
				assert(pages == 1 && last.ric == 123456u * 8 + frame);
				assert(last.function == frame % 4 && !strcmp(last.text, "HELLO PAGER"));
				assert(rx.stats.locked && rx.stats.inverted == (bool)polarity);
				word(POCSAG_SYNC);
				page(frame, frame % 4, 0);
				assert(pages == 2);
			}
	start(512, false, true);
	for (unsigned i = 0; i < 16; ++i)
		word(POCSAG_IDLE);
	assert(!pages && rx.stats.samples && rx.stats.valid == 16);
	start(512, false, false);
	word(encode(123456u << 2));
	word(encode(0x100000u | 0x12345u));
	pocsag_gap(&rx);
	word(POCSAG_IDLE);
	assert(!pages && !rx.stats.locked);
	start(512, false, false);
	page(7, 0, 7);
	assert(!pages && rx.stats.invalid);
	word(0);
	assert(!rx.stats.locked);
	word(POCSAG_SYNC);
	page(0, 0, 0);
	assert(pages == 1);
	pocsag_gap(&rx);
	assert(!rx.stats.locked);
	service_test();
	puts("pocsagTest: passed");
}
