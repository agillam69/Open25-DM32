// SPDX-License-Identifier: MIT
// Open25: the channel announcements (core/voice/voice_pack.c) against a fake flash and beep path
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "config.h"
#include "voice/voice_pack.h"
#include "radio/beep.h"
#include "board.h"
#include "storage/storage.h"
#include "codeplug/codeplug.h"

static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c); fails++; } } while (0)

// The flash: the pack at VP_ADDR, each word's clip a run of one u-law byte (its index + 1, so it can be told apart)
static uint8_t flash[VP_AREA];
static bool fake_read(uint32_t addr, void *buf, uint32_t len)
{
	if (addr < VP_ADDR || addr + len > VP_ADDR + VP_AREA) {
		memset(buf, 0xFF, len);
		return true;
	}
	memcpy(buf, flash + (addr - VP_ADDR), len);
	return true;
}
static const hal_flash_t fake_flash = { .read = fake_read };
const board_t board = { .flash = &fake_flash };

void storage_lock(void) {}
void storage_unlock(void) {}
uint32_t storage_crc32(uint32_t crc, const void *buf, uint32_t len)
{
	const uint8_t *p = buf;
	crc = ~crc;
	while (len--) {
		crc ^= *p++;
		for (int k = 0; k < 8; k++) {
			crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
		}
	}
	return ~crc;
}
static uint32_t serial = 1;
uint32_t codeplug_serial(void) { return serial; }
bool codeplug_channel_name(uint16_t number, char out[CODEPLUG_NAME_LEN + 1])
{
	const char *n = number == 50 ? "FG 08" : number == 51 ? "FG ALL" : number == 52 ? "Fireground 526  " : number == 53 ? "CH385 Dispatch 2" : NULL;
	if (n == NULL) {
		return false;
	}
	strcpy(out, n);
	return true;
}

// The beep path: the source handed over, and busy until it says it's done
static bool (*src)(int16_t *, unsigned);
static bool busy_beep;
static uint8_t last_level;
void beep_play_pcm(bool (*s)(int16_t *, unsigned), uint8_t level, bool shared)
{
	src = s;
	busy_beep = true;
	last_level = level;
}
bool beep_busy(void) { return busy_beep; }

static void put32(uint8_t *p, uint32_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24); }
static void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }

#define CLIP 400u	// 50 ms a word
#define NWORDS (VPW_COUNT + 2)	// the built-in words, then two channels' own clips
static uint16_t pack_rate = VP_RATE;
static unsigned voiced;	// output samples that were speech in the last heard()
static void make_pack(bool corrupt)
{
	memset(flash, 0xFF, sizeof flash);
	uint8_t *d = flash + (VP_DATA - VP_ADDR);
	uint32_t n = 0;
	for (unsigned w = 0; w < NWORDS; w++) {
		put32(flash + VP_HDR + w * 8u, n);
		put32(flash + VP_HDR + w * 8u + 4u, CLIP);
		memset(d + n, (int)(w + 1u), CLIP);
		n += CLIP;
	}
	put32(flash, VP_MAGIC);
	put16(flash + 4, VP_VERSION);
	put16(flash + 6, NWORDS);
	// Version 2's channel map: channel 7 and channel 40 have their own clips
	put16(flash + VP_MAP_OFF, 6);
	put16(flash + VP_MAP_OFF + 2, 0);
	put16(flash + VP_MAP_OFF + 4, 7);
	put16(flash + VP_MAP_OFF + 6, VPW_COUNT);
	put16(flash + VP_MAP_OFF + 8, 40);
	put16(flash + VP_MAP_OFF + 10, VPW_COUNT + 1);
	// Channels 50-53 share one clip, then the number their names end in
	for (unsigned i = 0; i < 4; i++) {
		put16(flash + VP_MAP_OFF + 12 + i * 4u, (uint16_t)(50u + i));
		put16(flash + VP_MAP_OFF + 14 + i * 4u, (uint16_t)(VPW_COUNT | VP_MAP_NUMBER));
	}
	put16(flash + 8, pack_rate);
	put16(flash + 10, VP_FMT_ULAW);
	put32(flash + 12, n);
	put32(flash + 16, storage_crc32(0, d, n));
	if (corrupt) {
		d[5] ^= 1;
	}
	serial++;
}

// Runs the radio and audio sides until the speech ends; the words heard, in order (a run of one u-law byte each)
static int16_t ulaw_of(uint8_t u)
{
	u = (uint8_t)~u;
	int t = (((u & 0x0F) << 3) + 0x84) << ((u & 0x70) >> 4);
	return (int16_t)((u & 0x80) ? 0x84 - t : t - 0x84);
}
static int heard(uint32_t *now, int *words, int max, bool busy_at_ms100)
{
	int n = 0;
	int16_t prev = 0;
	bool any = false;
	voiced = 0;
	for (int step = 0; step < 2000; step++) {
		vp_poll(busy_at_ms100 && step == 24, 5, false, *now);
		if (busy_beep && src != NULL) {
			int16_t b[160];
			bool more = src(b, 160);
			for (int i = 0; i < 160; i++) {
				voiced += b[i] != 0;
				if (b[i] != 0 && (!any || b[i] != prev)) {
					for (int w = 0; w < NWORDS; w++) {
						if (ulaw_of((uint8_t)(w + 1)) == b[i] && n < max) {
							words[n++] = w;
						}
					}
				}
				any = b[i] != 0;
				prev = b[i];
			}
			if (!more) {
				busy_beep = false;
			}
		}
		*now += 20;
		if (!busy_beep && step > 60) {
			vp_stats_t st;
			vp_get_stats(&st);
			(void)st;
		}
	}
	return n;
}

int main(void)
{
	uint8_t w[4];
	CHECK(vp_number_words(7, w) == 1 && w[0] == 7);
	CHECK(vp_number_words(42, w) == 2 && w[0] == VPW_TWENTY + 2 && w[1] == 2);
	CHECK(vp_number_words(30, w) == 1 && w[0] == VPW_TWENTY + 1);
	CHECK(vp_number_words(105, w) == 3 && w[0] == 1 && w[1] == VPW_HUNDRED && w[2] == 5);
	CHECK(vp_number_words(200, w) == 2 && w[0] == 2 && w[1] == VPW_HUNDRED);

	uint32_t now = 1000;
	int got[32];

	// No pack: nothing is said, and the pack reads bad
	memset(flash, 0xFF, sizeof flash);
	vp_set_enabled(true);
	vp_channel(3, 0, now);
	CHECK(heard(&now, got, 32, false) == 0);
	CHECK(!vp_ready());

	// A good pack: "channel twelve"
	make_pack(false);
	for (int i = 0; i < 200; i++) {
		vp_poll(false, 5, false, now);
		now += 20;
	}
	CHECK(vp_ready());
	vp_channel(12, 0, now);
	int n = heard(&now, got, 32, false);
	CHECK(n == 2 && got[0] == VPW_CHANNEL && got[1] == 12);
	CHECK(last_level == 5);

	// "Zone two, channel thirty one"; a second change while waiting replaces the first
	vp_channel(9, 0, now);
	vp_zone(2, 31, 0, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 5 && got[0] == VPW_ZONE && got[1] == 2 && got[2] == VPW_CHANNEL && got[3] == VPW_TWENTY + 1 && got[4] == 1);

	// A channel with its own clip: the clip in place of "Channel n"; one without: "Channel n"
	CHECK(vp_channel_clip(7) == VPW_COUNT && vp_channel_clip(40) == VPW_COUNT + 1);
	CHECK(vp_channel_clip(8) == -1 && vp_channel_clip(0) == -1 && vp_channel_clip(1) == -1 && vp_channel_clip(99) == -1);
	vp_channel(3, 7, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 1 && got[0] == VPW_COUNT);
	vp_zone(2, 5, 40, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 3 && got[0] == VPW_ZONE && got[1] == 2 && got[2] == VPW_COUNT + 1);
	vp_channel(3, 8, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 2 && got[0] == VPW_CHANNEL && got[1] == 3);
	// A clip with the number from the channel name: "FG 08" -> clip, "eight"; "FG ALL" -> the clip alone;
	// "Fireground 526" -> clip, "five hundred twenty six"
	CHECK(vp_channel_clip(50) == VPW_COUNT);
	vp_channel(3, 50, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 2 && got[0] == VPW_COUNT && got[1] == 8);
	vp_channel(3, 51, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 1 && got[0] == VPW_COUNT);
	vp_channel(3, 52, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 5 && got[0] == VPW_COUNT && got[1] == 5 && got[2] == VPW_HUNDRED && got[3] == VPW_TWENTY && got[4] == 6);
	// "CH385 Dispatch 2" -> clip, "three hundred eighty five" (the leading number wins)
	vp_channel(3, 53, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 5 && got[0] == VPW_COUNT && got[1] == 3 && got[2] == VPW_HUNDRED && got[3] == VPW_TWENTY + 6 && got[4] == 5);
	vp_status(false, 1, 4, 7, 0, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 3 && got[0] == VPW_ZONE && got[1] == 1 && got[2] == VPW_COUNT);

	// Off: channel changes are quiet, the status is still said (asked for)
	vp_set_enabled(false);
	vp_channel(4, 0, now);
	CHECK(heard(&now, got, 32, false) == 0);
	vp_request_status();
	CHECK(vp_take_status_request());
	CHECK(!vp_take_status_request());
	vp_status(true, 1, 1, 0, 477275000u, now);
	n = heard(&now, got, 32, false);
	// "V F O, four hundred seventy seven point two seven five megahertz"
	CHECK(n >= 9 && got[0] == VPW_VFO && got[1] == 4 && got[2] == VPW_HUNDRED && got[3] == VPW_TWENTY + 5 && got[4] == 7 &&
	      got[5] == VPW_POINT && got[n - 1] == VPW_MEGAHERTZ);

	// A call cuts it
	vp_set_enabled(true);
	vp_zone(10, 100, 0, now);
	vp_stats_t st0, st1;
	vp_get_stats(&st0);
	heard(&now, got, 32, true);
	vp_get_stats(&st1);
	CHECK(st1.cut == st0.cut + 1);

	// A bad CRC: nothing said
	make_pack(true);
	for (int i = 0; i < 200; i++) {
		vp_poll(false, 5, false, now);
		now += 20;
	}
	CHECK(!vp_ready());
	vp_channel(5, 0, now);
	CHECK(heard(&now, got, 32, false) == 0);

	// A 4 kHz pack (VP_RATE / 2): the same words, each byte played twice as long
	make_pack(false);
	for (int i = 0; i < 200; i++) {
		vp_poll(false, 5, false, now);
		now += 20;
	}
	vp_channel(3, 7, now);
	n = heard(&now, got, 32, false);
	unsigned full = voiced;
	CHECK(n == 1 && got[0] == VPW_COUNT && full >= CLIP && full <= CLIP + 2u);
	pack_rate = VP_RATE / 2u;
	make_pack(false);
	for (int i = 0; i < 200; i++) {
		vp_poll(false, 5, false, now);
		now += 20;
	}
	CHECK(vp_ready());
	vp_channel(3, 7, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 1 && got[0] == VPW_COUNT && voiced >= 2u * CLIP - 1u && voiced <= 2u * CLIP + 2u);
	vp_zone(2, 5, 40, now);
	n = heard(&now, got, 32, false);
	CHECK(n == 3 && got[0] == VPW_ZONE && got[1] == 2 && got[2] == VPW_COUNT + 1);
	// another rate: refused
	pack_rate = 11025u;
	make_pack(false);
	for (int i = 0; i < 200; i++) {
		vp_poll(false, 5, false, now);
		now += 20;
	}
	CHECK(!vp_ready());
	pack_rate = VP_RATE;

	printf("voicePackTest: %s\n", fails ? "FAILED" : "ok");
	return fails != 0;
}
