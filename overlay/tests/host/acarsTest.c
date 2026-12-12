// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// Generate synthetic VHF ACARS audio. No receiver, recordings, or network.
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "acars/acars.h"

static uint8_t odd(uint8_t ch) { return ch | (__builtin_parity((unsigned)ch) ? 0 : 0x80u); }

static uint16_t checksum(const uint8_t *p, unsigned n)
{
	uint16_t msb = 0;
	while (n--) {
		uint8_t ch = *p++;
		for (unsigned i = 0; i < 8; i++) {
			bool carry = ((msb >> 15) ^ (ch >> i)) & 1u;
			msb = (uint16_t)((msb << 1) ^ (carry ? 0x1021u : 0));
		}
	}
	uint16_t lsb = 0;
	for (unsigned i = 0; i < 16; i++)
		lsb = (uint16_t)((lsb << 1) | ((msb >> i) & 1u));
	return lsb;
}

static void burst(acars_rx_t *rx, const char *text, double phase, bool corrupt, bool bad_parity, uint8_t suffix)
{
	static const uint8_t header[] = { '2', '.', 'V', 'H', 'T', 'E', 'S', 'T', 0x06, 'Q', '0', 'A' };
	uint8_t bytes[32 + ACARS_HEADER_SIZE + ACARS_TEXT_MAX + 4];
	unsigned n = 0;
	while (n < 25)
		bytes[n++] = 0xff;
	bytes[n++] = odd('+');
	bytes[n++] = odd('*');
	bytes[n++] = odd(0x16);
	bytes[n++] = odd(0x16);
	bytes[n++] = odd(0x01);
	unsigned start = n;
	for (unsigned i = 0; i < sizeof header; i++)
		bytes[n++] = odd(header[i]);
	if (text) {
		bytes[n++] = odd(0x02);
		for (; *text; text++)
			bytes[n++] = odd((uint8_t)*text);
	}
	bytes[n++] = odd(suffix);
	if (bad_parity)
		bytes[start + 1] ^= 0x80;
	uint16_t crc = checksum(bytes + start, n - start);
	bytes[n++] = (uint8_t)(crc ^ (corrupt ? 1u : 0u));
	bytes[n++] = (uint8_t)(crc >> 8);
	// Simulate a burst whose postamble was lost. The checked block is complete.
	bytes[n++] = 0xff;
	static const double pi = 3.14159265358979323846;
	unsigned prev = 0;
	bool previous_bit = true;
	bool current_bit = true;
	int16_t pcm[79];
	unsigned used = 0;
	uint32_t noise = 7;
	for (unsigned i = 0; i * 3u / 10u < n * 8u; i++) {
		unsigned bit = i * 3u / 10u;
		while (prev < bit) {
			if (previous_bit != current_bit)
				phase += pi;
			previous_bit = current_bit;
			prev++;
			current_bit = (bytes[prev / 8u] & (1u << (prev % 8u))) != 0;
		}
		// ARINC 618 uses a full cycle for an unchanged bit and a half cycle for a transition.
		bool same = current_bit == previous_bit;
		double fraction = (double)(i * 3u % 10u) / 10.0;
		noise = noise * 1664525u + 1013904223u;
		pcm[used++] = (int16_t)(6000 * sin(phase + fraction * pi * (same ? 2.0 : 1.0)) +
					(int)((noise >> 24) & 127u) - 64);
		if (used == sizeof pcm / sizeof pcm[0]) {
			acars_rx_samples(rx, pcm, used);
			used = 0;
		}
	}
	acars_rx_samples(rx, pcm, used);
}

int main(void)
{
	assert(checksum((const uint8_t *)"123456789", 9) == 0x2189);
	acars_rx_t rx = { 0 };
	const int16_t pcm[] = {0, -32768, 10, 0};
	acars_rx_samples(&rx, pcm, sizeof pcm / sizeof pcm[0]);
	assert(rx.stats.samples == 4 && rx.stats.pcm_peak == 32768 && !rx.stats.syncs);
	acars_message_t m;
	for (unsigned phase = 0; phase < 12; phase++) {
		acars_rx_reset(&rx);
		burst(&rx, "SYNTHETIC TEST", phase * 0.51, false, false, phase & 1u ? 0x17 : 0x03);
		assert(rx.next_id == phase + 1u);
		assert(rx.stats.samples && rx.stats.pcm_peak && rx.stats.syncs && rx.stats.decoded == 1);
		assert(acars_message(&rx, 0, false, &m));
		assert(m.id == phase + 1u && !strcmp(m.address, ".VHTEST") &&
		       !strcmp(m.label, "Q0") && !strcmp(m.text, "SYNTHETIC TEST"));
	}
	assert(rx.count == ACARS_INBOX_SIZE && !acars_message(&rx, 1, true, &m));
	acars_rx_reset(&rx);
	assert(!rx.stats.samples && !rx.stats.pcm_peak && !rx.stats.syncs && !rx.stats.decoded);
	burst(&rx, "BAD CRC", 0.2, true, false, 0x03);
	assert(rx.next_id == 12 && rx.stats.crc_errors && !rx.stats.decoded);
	acars_rx_reset(&rx);
	burst(&rx, "BAD PARITY", 1.7, false, true, 0x03);
	assert(rx.next_id == 12 && rx.stats.parity_errors && !rx.stats.decoded);
	char maximum[ACARS_TEXT_MAX + 1];
	memset(maximum, 'A', ACARS_TEXT_MAX);
	maximum[ACARS_TEXT_MAX] = 0;
	acars_rx_reset(&rx);
	burst(&rx, maximum, 0.8, false, false, 0x03);
	assert(acars_message(&rx, 13, true, &m) && !strcmp(m.text, maximum));
	assert(rx.unread == ACARS_INBOX_SIZE && m.unread);
	acars_ack(&rx, m.id);
	assert(acars_message(&rx, m.id, true, &m) && !m.unread);
	assert(rx.unread == ACARS_INBOX_SIZE - 1);
	acars_ack(&rx, 0);
	assert(rx.unread == 0 && rx.count == ACARS_INBOX_SIZE);
	acars_rx_reset(&rx);
	burst(&rx, NULL, 0, false, false, 0x03);
	assert(acars_message(&rx, 14, true, &m) && !strcmp(m.label, "Q0") && !m.text[0]);
	acars_clear(&rx);
	assert(rx.count == 0 && rx.unread == 0 && !acars_message(&rx, 0, false, &m));
	puts("acarsTest: passed");
}
