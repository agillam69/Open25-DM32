// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// VHF ACARS (ARINC 618): 2400 bit/s, 1200 Hz for a bit change and 2400 Hz for no change,
// 7-bit characters with odd parity, LSB first. The BCS includes parity bits.
#include "acars.h"
#include <string.h>

#define ACARS_SYNC 0x011616u	// SYN, SYN, SOH in a right-shifting LSB-first register
#define ACARS_ETX 0x03u
#define ACARS_ETB 0x17u
#define ACARS_STX 0x02u
#define ACARS_DUP_SAMPLES (ACARS_AUDIO_HZ / 20u)

static uint16_t bcs_byte(uint16_t crc, uint8_t byte)
{
	crc ^= byte;
	for (unsigned i = 0; i < 8; i++)
		crc = (uint16_t)((crc >> 1) ^ ((crc & 1u) ? 0x8408u : 0u));
	return crc;
}

static void deliver(acars_rx_t *rx, const acars_lane_t *lane)
{
	uint16_t crc = 0;
	for (unsigned i = 0; i < lane->length; i++)
		crc = bcs_byte(crc, lane->data[i]);
	// Multiple timing phases often decode the same burst.
	if (rx->count && rx->last_crc == crc && rx->stats.samples - rx->last_at < ACARS_DUP_SAMPLES)
		return;
	rx->last_crc = crc;
	rx->last_at = rx->stats.samples;
	rx->stats.decoded++;
	acars_message_t *m = &rx->inbox[rx->next];
	if (++rx->next_id == 0)
		rx->next_id++;
	if (m->unread)
		rx->unread--;
	m->id = rx->next_id;
	m->unread = true;
	rx->unread++;
	for (unsigned i = 0; i < 7; i++)
		m->address[i] = (char)(lane->data[i + 1u] & 0x7Fu);
	m->address[7] = 0;
	for (unsigned i = 0; i < 2; i++)
		m->label[i] = (char)(lane->data[i + 9u] & 0x7Fu);
	m->label[2] = 0;
	const unsigned text_start = ACARS_HEADER_SIZE + 1u;
	unsigned n = lane->length > text_start ? lane->length - text_start - 1u : 0;
	for (unsigned i = 0; i < n; i++) {
		uint8_t ch = lane->data[text_start + i] & 0x7Fu;
		m->text[i] = ch == '\r' || ch == '\n' ? '\n' : ch >= 32u && ch < 127u ? (char)ch : ' ';
	}
	m->text[n] = 0;
	rx->next = (uint8_t)((rx->next + 1u) % ACARS_INBOX_SIZE);
	if (rx->count < ACARS_INBOX_SIZE)
		rx->count++;
}

static void character(acars_rx_t *rx, acars_lane_t *lane, uint8_t byte)
{
	if (lane->suffix) {
		lane->crc = bcs_byte(lane->crc, byte);
		// The BCS covers the block through ETX or ETB. The trailing DEL is outside it.
		if (++lane->bcs_bytes == 2u) {
			if (lane->crc != 0)
				rx->stats.crc_errors++;
			else
				deliver(rx, lane);
			lane->frame = false;
		}
		return;
	}
	if (!__builtin_parity((unsigned)byte)) {
		rx->stats.parity_errors++;
		lane->frame = false;
		return;
	}
	uint8_t ch = byte & 0x7Fu;
	bool end = ch == ACARS_ETX || ch == ACARS_ETB;
	if (lane->length == sizeof lane->data ||
	    (lane->length == ACARS_HEADER_SIZE && ch != ACARS_STX && !end)) {
		rx->stats.format_errors++;
		lane->frame = false;
		return;
	}
	lane->data[lane->length++] = byte;
	lane->crc = bcs_byte(lane->crc, byte);
	lane->suffix = lane->length > ACARS_HEADER_SIZE && end;
}

static void symbol(acars_rx_t *rx, acars_lane_t *lane, bool same)
{
	// The initial differential state is arbitrary. Resolve it when character sync arrives.
	lane->decoded_bit ^= !same;
	lane->sync = (lane->sync >> 1) | ((uint32_t)lane->decoded_bit << 23);
	if (!lane->frame) {
		if (lane->sync == ACARS_SYNC || lane->sync == (ACARS_SYNC ^ 0xFFFFFFu)) {
			rx->stats.syncs++;
			lane->inverted = lane->sync != ACARS_SYNC;
			lane->frame = true;
			lane->suffix = false;
			lane->bits = lane->byte = lane->bcs_bytes = 0;
			lane->crc = lane->length = 0;
		}
		return;
	}
	bool one = lane->decoded_bit ^ lane->inverted;
	lane->byte = (uint8_t)((lane->byte >> 1) | ((uint8_t)one << 7));
	if (++lane->bits == 8u) {
		lane->bits = 0;
		character(rx, lane, lane->byte);
	}
}

// Resampled to four samples per bit. For a sinusoid, a + c = 2*cos(w)*b.
// Compare the two tone hypotheses over both three-sample windows without estimating carrier phase.
static void symbol_sample(acars_rx_t *rx, int16_t audio)
{
	rx->audio[rx->sample_pos] = audio;
	rx->sample_pos = (uint8_t)((rx->sample_pos + 1u) & 3u);
	if (rx->sample_count < 4u && ++rx->sample_count < 4u)
		return;
	unsigned p = rx->sample_pos;
	int a = rx->audio[p] / 16;
	int b = rx->audio[(p + 1u) & 3u] / 16;
	int c = rx->audio[(p + 2u) & 3u] / 16;
	int d = rx->audio[(p + 3u) & 3u] / 16;
	int x = a + c, y = b + d;	// 2400 Hz: 2*cos(pi/2) = 0
	int u = x - 181 * b / 128, v = y - 181 * c / 128;	// 1200 Hz: 2*cos(pi/4)
	symbol(rx, &rx->lane[p], x * x + y * y < u * u + v * v);
}

void acars_rx_reset(acars_rx_t *rx)
{
	memset(rx->lane, 0, sizeof rx->lane);
	rx->phase = rx->sample_pos = rx->sample_count = 0;
	rx->have_previous = false;
	rx->stats = (acars_stats_t){0};
	rx->last_at = 0u - ACARS_DUP_SAMPLES;
}

void acars_rx_samples(acars_rx_t *rx, const int16_t *samples, size_t count)
{
	while (count--) {
		int16_t next = *samples++;
		rx->stats.samples++;
		unsigned magnitude = next < 0 ? (unsigned)-(int32_t)next : (unsigned)next;
		if (magnitude > rx->stats.pcm_peak)
			rx->stats.pcm_peak = (uint16_t)magnitude;
		if (rx->have_previous) {
			// 8 to 9.6 kHz: output positions advance by five sixths of an input sample.
			while (rx->phase < 6u) {
				int audio = rx->previous + ((int)next - rx->previous) * rx->phase / 6;
				symbol_sample(rx, (int16_t)audio);
				rx->phase += 5u;
			}
			rx->phase -= 6u;
		}
		rx->previous = next;
		rx->have_previous = true;
	}
}

bool acars_message(const acars_rx_t *rx, uint16_t index, bool by_id, acars_message_t *out)
{
	for (unsigned i = 0; i < rx->count; i++) {
		const acars_message_t *m = &rx->inbox[(rx->next + ACARS_INBOX_SIZE - 1u - i) % ACARS_INBOX_SIZE];
		if (index == (by_id ? m->id : i)) {
			*out = *m;
			return true;
		}
	}
	return false;
}

void acars_ack(acars_rx_t *rx, uint16_t id)
{
	for (unsigned i = 0; i < ACARS_INBOX_SIZE; i++) {
		acars_message_t *m = &rx->inbox[i];
		if (m->unread && (!id || m->id == id)) {
			m->unread = false;
			rx->unread--;
		}
	}
}

void acars_clear(acars_rx_t *rx)
{
	memset(rx->inbox, 0, sizeof rx->inbox);
	rx->count = rx->unread = rx->next = 0;
}
