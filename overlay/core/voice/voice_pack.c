// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors
// Open25: channel announcements (voice_pack.h). The radio task checks the pack (header, then its CRC a
// piece per poll), turns an event into words, and keeps a small ring of u-law bytes filled from the flash while the
// beep path's audio side takes samples from it (vp_pcm). A late flash read plays silence for the block (counted).
#include "config.h"
#include <string.h>
#include "voice/voice_pack.h"
#include "radio/beep.h"
#include "board.h"
#include "storage/storage.h"
#include "codeplug/codeplug.h"

#if CONFIG_VOICE_ANNOUNCE

#define LOAD(x)		__atomic_load_n(&(x), __ATOMIC_ACQUIRE)
#define STORE(x, v)	__atomic_store_n(&(x), (v), __ATOMIC_RELEASE)

#define RING		2048u		// 256 ms of samples (a power of two)
#define QUEUE		24u		// words of one announcement
#define GAP_BYTES	(half ? VP_RATE * 20u / 1000u : VP_RATE * 40u / 1000u)	// 40 ms between words
// A pack at VP_RATE / 2 (4 kHz): each byte plays for two output samples, the second between it and the next
#define SETTLE_MS	350u		// the knob stopped (only the channel it rests on is said), the key beep is over
#define STALE_MS	3000u		// an announcement still waiting this long (receiving all along) is dropped

static bool enabled;
static bool half;		// the pack is at VP_RATE / 2
static int16_t prev_s;
static bool phase;

// The pack (radio task)
static uint8_t pack;		// vp_stats_t.pack
static uint16_t words, map_n;
static uint32_t bytes, crc_want, crc_at, crc;
static uint32_t serial_seen;
static bool serial_known;

// The announcement waiting (radio task)
static uint8_t q[QUEUE];
static uint8_t q_n;
static uint32_t q_due, q_made;

// The one playing: its pieces (radio task), the ring (radio task writes, audio side reads)
static uint32_t seg_addr[QUEUE], seg_len[QUEUE];
static uint8_t seg_n, fill_seg;
static uint32_t fill_off;	// in the piece, then its gap (seg_len .. seg_len + GAP_BYTES)
static uint8_t ring[RING];
static uint32_t wr, rd, total;
static bool cancel;
static bool playing;
static volatile bool status_req;
static vp_stats_t stats;

static bool flash_read(uint32_t addr, void *buf, uint32_t n)
{
	if (board.flash == NULL || board.flash->read == NULL) {
		return false;
	}
	storage_lock();
	bool ok = board.flash->read(addr, buf, n);
	storage_unlock();
	return ok;
}

static uint32_t get32(const uint8_t *p)
{
	return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static uint16_t get16(const uint8_t *p)
{
	return (uint16_t)(p[0] | p[1] << 8);
}

static int16_t ulaw(uint8_t u)
{
	u = (uint8_t)~u;
	int32_t t = ((int32_t)(u & 0x0Fu) << 3) + 0x84;
	t <<= (u & 0x70u) >> 4;
	return (int16_t)((u & 0x80u) ? 0x84 - t : t - 0x84);
}

void vp_set_enabled(bool on)
{
	enabled = on;
}

bool vp_enabled(void)
{
	return enabled;
}

uint8_t vp_number_words(uint16_t n, uint8_t *w)
{
	uint8_t k = 0;
	if (n > 999) {
		n = 999;
	}
	if (n >= 100) {
		w[k++] = (uint8_t)(VPW_ZERO + n / 100u);
		w[k++] = VPW_HUNDRED;
		n %= 100u;
		if (n == 0) {
			return k;
		}
	}
	if (n < 20) {
		w[k++] = (uint8_t)(VPW_ZERO + n);
	} else {
		w[k++] = (uint8_t)(VPW_TWENTY + n / 10u - 2u);
		if (n % 10u != 0) {
			w[k++] = (uint8_t)(VPW_ZERO + n % 10u);
		}
	}
	return k;
}

static void q_word(uint8_t w)
{
	if (q_n < QUEUE) {
		q[q_n++] = w;
	}
}

static void q_number(uint16_t n)
{
	uint8_t w[4];
	uint8_t k = vp_number_words(n, w);
	for (uint8_t i = 0; i < k; i++) {
		q_word(w[i]);
	}
}

// A map entry's word with VP_MAP_NUMBER set: the clip, then the number that ends the channel's name ("FG 08": a
// shared "Fireground" clip, then "eight"), so a run of numbered channels takes one clip. -1: no clip
static int map_word(uint16_t id)
{
	if (pack != 2 || id == 0 || map_n == 0) {
		return -1;
	}
	uint16_t lo = 0, hi = map_n;	// binary search over the sorted map, an entry read at a time
	while (lo < hi) {
		uint16_t mid = (uint16_t)((lo + hi) / 2u);
		uint8_t e[4];
		if (!flash_read(VP_ADDR + VP_MAP_OFF + 4u + (uint32_t)mid * 4u, e, sizeof e)) {
			return -1;
		}
		uint16_t ch = get16(e), w = get16(e + 2);
		if (ch == id) {
			uint16_t c = (uint16_t)(w & ~VP_MAP_NUMBER);
			return c >= VPW_COUNT && c < words ? (int)w : -1;
		}
		if (ch < id) {
			lo = (uint16_t)(mid + 1u);
		} else {
			hi = mid;
		}
	}
	return -1;
}

int vp_channel_clip(uint16_t id)
{
	int w = map_word(id);
	return w < 0 ? -1 : (int)(w & ~VP_MAP_NUMBER);
}

// The number that ends a channel name ("FG 08" -> 8, "Fireground 526" -> 526); -1 when it ends in no digits
static int name_number(uint16_t id)
{
	char name[CODEPLUG_NAME_LEN + 1];
	if (!codeplug_channel_name(id, name)) {
		return -1;
	}
	// A name that starts "CH" and digits ("CH385 Dispatch") gives that number
	if ((name[0] == 'C' || name[0] == 'c') && (name[1] == 'H' || name[1] == 'h') &&
	    name[2] >= '0' && name[2] <= '9') {
		int n = 0;
		for (size_t i = 2; i < 6 && name[i] >= '0' && name[i] <= '9'; i++) {
			n = n * 10 + (name[i] - '0');
		}
		return n;
	}
	size_t e = strlen(name);
	while (e > 0 && name[e - 1] == ' ') {
		e--;
	}
	size_t b = e;
	while (b > 0 && name[b - 1] >= '0' && name[b - 1] <= '9' && e - b < 4) {
		b--;
	}
	if (b == e) {
		return -1;
	}
	int n = 0;
	for (size_t i = b; i < e; i++) {
		n = n * 10 + (name[i] - '0');
	}
	return n;
}

// "Channel n", or the channel's own clip (and the number its name ends in)
static void q_channel(uint16_t number, uint16_t id)
{
	int w = map_word(id);
	if (w >= 0) {
		q_word((uint8_t)(w & 0xFF));
		int n = (w & VP_MAP_NUMBER) ? name_number(id) : -1;
		if (n >= 0) {
			q_number((uint16_t)n);
		}
		return;
	}
	q_word(VPW_CHANNEL);
	q_number(number);
}

// A new announcement replaces the one waiting, and cuts the one playing
static void q_begin(uint32_t now_ms)
{
	q_n = 0;
	q_due = now_ms + SETTLE_MS;
	q_made = now_ms;
	if (playing) {
		STORE(cancel, true);
	}
}

void vp_channel(uint16_t number, uint16_t id, uint32_t now_ms)
{
	if (!enabled) {
		return;
	}
	q_begin(now_ms);
	q_channel(number, id);
}

void vp_zone(uint16_t zone, uint16_t channel, uint16_t id, uint32_t now_ms)
{
	if (!enabled) {
		return;
	}
	q_begin(now_ms);
	q_word(VPW_ZONE);
	q_number(zone);
	q_channel(channel, id);
}

bool vp_ready(void)
{
	return pack == 2;
}

void vp_request_status(void)
{
	status_req = true;
}

bool vp_take_status_request(void)
{
	if (!status_req) {
		return false;
	}
	status_req = false;
	return true;
}

void vp_status(bool vfo, uint16_t zone, uint16_t channel, uint16_t id, uint32_t hz, uint32_t now_ms)
{
	// Asked for by a key: said even with announcements off, if there is a pack
	q_begin(now_ms);
	q_due = now_ms;
	if (vfo) {
		q_word(VPW_VFO);
	} else {
		q_word(VPW_ZONE);
		q_number(zone);
		q_channel(channel, id);
		return;		// a channel: its name (clip) or number, not the frequency
	}
	if (hz == 0) {
		return;
	}
	// MHz, then the kHz part digit by digit without its trailing zeros: 477.275 -> "477 point 2 7 5"
	q_number((uint16_t)(hz / 1000000u));
	uint32_t frac = (hz % 1000000u) / 1000u;	// kHz, 3 digits
	if (hz % 1000u >= 500u && frac < 999u) {
		frac++;
	}
	if (frac != 0) {
		uint8_t d[3] = { (uint8_t)(frac / 100u), (uint8_t)(frac / 10u % 10u), (uint8_t)(frac % 10u) };
		uint8_t last = d[2] != 0 ? 3 : d[1] != 0 ? 2 : 1;
		q_word(VPW_POINT);
		for (uint8_t i = 0; i < last; i++) {
			q_word((uint8_t)(VPW_ZERO + d[i]));
		}
	}
	q_word(VPW_MEGAHERTZ);
}

// The pack's header, then its CRC a ring's worth per poll (the ring is free while nothing plays)
static void pack_step(void)
{
	if (playing) {
		return;
	}
	if (pack == 0) {
		uint8_t h[VP_HDR];
		pack = 3;
		uint16_t ver = 0;
		if (!flash_read(VP_ADDR, h, sizeof h) || get32(h) != VP_MAGIC || (ver = get16(h + 4)) < 1u || ver > VP_VERSION ||
		    (get16(h + 8) != VP_RATE && get16(h + 8) != VP_RATE / 2u) || get16(h + 10) != VP_FMT_ULAW) {
			return;
		}
		half = get16(h + 8) != VP_RATE;
		words = get16(h + 6);
		bytes = get32(h + 12);
		crc_want = get32(h + 16);
		if (words == 0 || words > VP_WORDS_MAX || bytes == 0 || bytes > VP_DATA_MAX) {
			return;
		}
		map_n = 0;
		uint8_t m[2];
		if (ver >= 2u && flash_read(VP_ADDR + VP_MAP_OFF, m, sizeof m) && get16(m) <= VP_MAP_MAX) {
			map_n = get16(m);
		}
		crc_at = 0;
		crc = 0;
		pack = 1;
		return;
	}
	if (pack != 1) {
		return;
	}
	uint32_t k = bytes - crc_at < RING ? bytes - crc_at : RING;
	if (!flash_read(VP_DATA + crc_at, ring, k)) {
		pack = 3;
		return;
	}
	crc = storage_crc32(crc, ring, k);
	crc_at += k;
	if (crc_at >= bytes) {
		pack = crc == crc_want ? 2 : 3;
	}
}

static void fill(void)
{
	for (;;) {
		uint32_t w = wr, room = RING - (w - LOAD(rd));
		if (room == 0 || fill_seg >= seg_n) {
			return;
		}
		uint32_t idx = w & (RING - 1u), run = RING - idx;
		uint32_t k = room < run ? room : run;
		if (fill_off < seg_len[fill_seg]) {
			uint32_t left = seg_len[fill_seg] - fill_off;
			if (k > left) {
				k = left;
			}
			if (!flash_read(seg_addr[fill_seg] + fill_off, &ring[idx], k)) {
				memset(&ring[idx], 0xFF, k);	// u-law silence: a flash fault plays as a gap
			}
		} else {
			uint32_t left = seg_len[fill_seg] + (fill_seg + 1u < seg_n ? GAP_BYTES : 0u) - fill_off;
			if (k > left) {
				k = left;
			}
			memset(&ring[idx], 0xFF, k);
		}
		fill_off += k;
		if (fill_off >= seg_len[fill_seg] + (fill_seg + 1u < seg_n ? GAP_BYTES : 0u)) {
			fill_seg++;
			fill_off = 0;
		}
		STORE(wr, w + k);
	}
}

static bool start(uint8_t level, bool shared)
{
	seg_n = 0;
	total = 0;
	for (uint8_t i = 0; i < q_n; i++) {
		uint8_t e[8];
		if (q[i] >= words || !flash_read(VP_ADDR + VP_HDR + (uint32_t)q[i] * 8u, e, sizeof e)) {
			continue;
		}
		uint32_t off = get32(e), len = get32(e + 4);
		if (len == 0 || off >= bytes || len > bytes - off) {
			continue;
		}
		seg_addr[seg_n] = VP_DATA + off;
		seg_len[seg_n] = len;
		seg_n++;
	}
	q_n = 0;
	for (uint8_t i = 0; i < seg_n; i++) {
		total += seg_len[i] + (i + 1u < seg_n ? GAP_BYTES : 0u);
	}
	if (seg_n == 0) {
		return false;
	}
	fill_seg = 0;
	fill_off = 0;
	STORE(rd, 0u);
	STORE(wr, 0u);
	STORE(cancel, false);
	prev_s = 0;
	phase = false;
	fill();
	playing = true;
	beep_play_pcm(vp_pcm, level, shared);
	return true;
}

void vp_poll(bool busy, uint8_t level, bool shared, uint32_t now_ms)
{
	uint32_t s = codeplug_serial();
	if (!serial_known || s != serial_seen) {
		serial_known = true;
		serial_seen = s;	// a CPS write (the pack's upload, too): look at the pack again
		if (!playing) {
			pack = 0;
		}
	}
	pack_step();
	if (playing) {
		uint32_t r = LOAD(rd);
		if (busy && !LOAD(cancel)) {
			STORE(cancel, true);
		}
		if (!LOAD(cancel)) {
			fill();
		}
		if (!beep_busy()) {	// over, cut by us, or another sound took the beep path
			playing = false;
			if (r >= total && !LOAD(cancel)) {
				stats.said++;
			} else {
				stats.cut++;
			}
		}
		return;
	}
	if (q_n == 0) {
		return;
	}
	if (now_ms - q_made > STALE_MS || pack == 3) {
		q_n = 0;
		return;
	}
	if (busy || pack != 2 || (int32_t)(now_ms - q_due) < 0 || beep_busy() || level == 0) {
		return;
	}
	start(level, shared);
}

bool vp_pcm(int16_t *out, unsigned n)
{
	if (LOAD(cancel)) {
		memset(out, 0, n * sizeof(int16_t));
		return false;
	}
	uint32_t r = LOAD(rd), w = LOAD(wr);
	bool late = false;
	for (unsigned i = 0; i < n; i++) {
		if (r < w) {
			int16_t s = ulaw(ring[r & (RING - 1u)]);
			if (!half) {
				out[i] = s;
				r++;
			} else if (!phase) {
				out[i] = (int16_t)(((int32_t)prev_s + s) / 2);
				phase = true;
			} else {
				out[i] = s;
				prev_s = s;
				phase = false;
				r++;
			}
		} else {
			out[i] = 0;
			late = late || r < total;
		}
	}
	if (late) {
		stats.late++;
	}
	STORE(rd, r);
	return r < total;
}

void vp_get_stats(vp_stats_t *out)
{
	*out = stats;
	out->pack = pack;
	out->words = words;
	out->bytes = bytes;
}

#endif
