// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors
// Open25: channel announcements. Spoken words (8 kHz G.711 u-law) kept in the data flash as a voice pack the
// PC makes and uploads (tools/voice_pack.py, the open-firmware CPS write). When the user changes channel or zone, the
// radio says "Channel 5" or "Zone 2, channel 1" through the beep path (beep_play_pcm), at the beep level. A key (long
// Channel Announce key or menu row) says the zone, the channel and the frequency. A channel can have its own clip (the
// codeplug editor's Voice tab): it is said in place of "Channel n". Nothing is transmitted.
//
// Threading: everything here runs in the radio task but vp_pcm (the audio side, through beep.c) and
// vp_request_status (any task: a flag).
#ifndef VOICE_PACK_H
#define VOICE_PACK_H
#include <stdbool.h>
#include <stdint.h>

#define VP_ADDR		0xE80000u	// 256 KB, inside openfw_end
#define VP_AREA		0x040000u
#define VP_DATA		(VP_ADDR + 0x1000u)	// the header sector first
#define VP_DATA_MAX	(VP_AREA - 0x1000u)
#define VP_MAGIC	0x5635324Fu	// bytes 4F 32 35 56, "O25V"
#define VP_VERSION	2u	// 1 (words only) is still read
#define VP_FMT_ULAW	1u
#define VP_RATE		8000u

// Header (little endian, at VP_ADDR): magic u32, version u16, words u16, rate u16, format u16, data bytes u32, crc32
// of the data u32 (storage_crc32), then per word: offset u32 (from VP_DATA), length u32 (0: the word is missing)
#define VP_HDR		20u
#define VP_WORDS_MAX	255u	// the built-in words, then the channels' own clips
// Version 2: the channel map at VP_ADDR + VP_MAP_OFF: count u16, 0 u16, then count x (codeplug channel number u16,
// 1-based; word u16), sorted by channel
#define VP_MAP_OFF	0x800u
#define VP_MAP_MAX	500u
#define VP_MAP_NUMBER	0x8000u		// a map word with this bit: the clip, then the number its channel name ends in (dev76)

// Word numbers (tools/voice_pack.py WORDS has the same order)
enum {
	VPW_ZERO = 0,		// 0..19: zero .. nineteen
	VPW_TWENTY = 20,	// 20..27: twenty, thirty .. ninety
	VPW_HUNDRED = 28,
	VPW_CHANNEL,
	VPW_ZONE,
	VPW_POINT,
	VPW_MEGAHERTZ,
	VPW_VFO,
	VPW_COUNT
};

typedef struct {
	uint8_t pack;		// 0 not checked yet, 1 checking, 2 good, 3 none or bad
	uint16_t words;
	uint32_t bytes;
	uint32_t said;		// announcements played to the end
	uint32_t cut;		// cut short (PTT, a call, another sound)
	uint32_t late;		// blocks the flash reads didn't keep up with (silence played)
} vp_stats_t;

void vp_set_enabled(bool on);
bool vp_enabled(void);
// The radio core's events (radio task)
// number: the channel's place in its zone; id: its codeplug channel number (1-based, 0 none), whose own clip goes
// in place of "Channel n" when it has one
void vp_channel(uint16_t number, uint16_t id, uint32_t now_ms);			// "Channel n"
void vp_zone(uint16_t zone, uint16_t channel, uint16_t id, uint32_t now_ms);	// "Zone z, channel n"
// The zone, the channel and the frequency ("VFO, 146 point 5 megahertz" in the VFO). Any task; vp_poll says it
void vp_request_status(void);
bool vp_ready(void);	// a good pack is in the flash (any task)
bool vp_take_status_request(void);
void vp_status(bool vfo, uint16_t zone, uint16_t channel, uint16_t id, uint32_t hz, uint32_t now_ms);
// The word of channel id's own clip, or -1 (radio task; the host tests too)
int vp_channel_clip(uint16_t id);
// Every radio poll. busy: receiving or transmitting (speech stops, none starts). Plays at level (1..100) on the beep
// path, shared as beep_play takes it
void vp_poll(bool busy, uint8_t level, bool shared, uint32_t now_ms);
void vp_get_stats(vp_stats_t *out);
// The audio side (beep.c): the next n samples; false once the speech is over (the rest is silence)
bool vp_pcm(int16_t *out, unsigned n);

// Words for a number 0..999 into w (room for 4); returns how many
uint8_t vp_number_words(uint16_t n, uint8_t *w);
#endif
