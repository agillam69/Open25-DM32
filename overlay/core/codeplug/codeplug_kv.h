// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// The codeplug settings area (docs/spec/codeplug-settings.md): keyed values in one sector of the open-firmware EEPROM
// image, for settings the open-firmware layout has no field for. Every call takes storage_lock, so any task may call
#ifndef RFOUNDRY_CODEPLUG_KV_H
#define RFOUNDRY_CODEPLUG_KV_H

#include <stdint.h>
#include <stdbool.h>
#include "codeplug/codeplug.h"	// CODEPLUG_DMR_ID_MAX

#define CODEPLUG_KV_ADDR	0xE000u		// in the EEPROM image: one STORAGE_SECTOR
#define CODEPLUG_KV_MAGIC	0x564B4652u	// bytes 52 46 4B 56, "RFKV"
#define CODEPLUG_KV_VERSION	1u
#define CODEPLUG_KV_HDR		16u		// the header length this version writes
// The continuation (docs/spec/codeplug-settings.md 2.4, Open25): the first area's header bytes 12-15 name another
// sector of the EEPROM image with more entries. Read after the first area, whose keys win; one level (a
// continuation's own bytes 12-15 are not followed). Tools put it at CODEPLUG_KV_CONT_ADDR
#define CODEPLUG_KV_CONT_ADDR	0xF000u
#define CODEPLUG_KV_IMAGE	0x10000u	// the EEPROM image's size: a continuation lies inside it

// Keys (docs/spec/codeplug-settings.md 3): a key's meaning never changes, a new meaning gets a new key
#define CODEPLUG_KEY_ARS_SERVER	0x0001u		// u32: the ARS presence server's DMR ID, 0 = ARS off
#define CODEPLUG_KEY_IP_GATEWAY	0x0002u		// u32: the off-net IP gateway radio's DMR ID, 0 = none
#define CODEPLUG_KEY_CALL_END_TONE	0x0003u	// bool: the tone when a DMR call heard ends
#define CODEPLUG_KEY_TOT_WARN_TONE	0x0004u	// bool: the tone before the TX time-out
#define CODEPLUG_KEY_BATTERY_TONE	0x0005u	// bool: the low and critical battery tones
#define CODEPLUG_KEY_TX_DENY_TONE	0x0006u	// bool: the tone when PTT is refused or a transmission cut
// Tier III systems' own records, key = base + system (docs/spec/dmr-trunking-codeplug.md 5)
#define CODEPLUG_KEY_T3_POLL	0x0800u		// the short data poll setting and reply, 0x0800-0x08FF
#define CODEPLUG_KEY_T3_SUPL	0x0900u		// the supplementary user data the radio offers, 0x0900-0x09FF
#define CODEPLUG_KEY_SIG_BEGIN	0x0007u		// record: the signaling tone of a transmission's start (radio/sigtone.h SIG_REC_LEN)
#define CODEPLUG_KEY_SIG_END	0x0008u		// record: ... of its end
// W2WFP build keys, in the development range (0x8000-0xFFFE, never in an upstream release): docs/spec/w2wfp.md
#define CODEPLUG_KEY_W2_PTT_DELAY	0x8001u	// uint: PTT held this many ms before the radio keys, 0 = none (max 3000)
#define CODEPLUG_KEY_W2_UPDOWN	0x8002u	// enum: what Up / Down change on Home: 0 channel, 1 zone, 2 talk target
#define CODEPLUG_KEY_W2_HOME	0x8004u	// enum: Home's layout, 0 standard, 1 simple (the zone and the channel's name)
#define CODEPLUG_KEY_W2_HIDE_TG	0x8006u	// bytes: bit n - 1 (byte (n - 1) / 8, bit (n - 1) % 8) set: channel n hides the talkgroup in simple mode
#define CODEPLUG_KEY_W2_TG_SHOW	0x8007u	// enum: simple mode's talkgroups, 0 the number and the name, 1 the number, 2 the name
#define CODEPLUG_KEY_W2_SYSTEMS	0x8008u	// bytes: the editor's KPG-style systems (w2wfp.md 7); the radio doesn't read it
#define CODEPLUG_KEY_W2_SYSMAP	0x8009u	// bytes: byte n - 1 is channel n's system + 1 (the editor's)
#define CODEPLUG_KEY_W2_NXDN_FM	0x800Cu	// enum: W2WFP NXDN 4800 transmit through the FM path, bit 0 on, 1 inverted, 2 filters off
#define CODEPLUG_KEY_W2_NXDN_FM_AMP	0x800Du	// uint: W2WFP FM path PCM of an outer symbol, 0 = the build's default
#define CODEPLUG_KEY_W2_PTT_LOCKED	0x800Fu	// enum: W2WFP PTT while the keys are locked, 0 off, 1 on (absent: the radio's own)
#define CODEPLUG_KEY_W2_NIGHT_COLOR	0x8010u	// enum: W2WFP night mode's hue, 0 red, 1 green
#define CODEPLUG_KEY_W2_NIGHT_LEVEL	0x8011u	// uint: W2WFP night mode's backlight percent, 1-100 (absent: 20)
// W2WFP scan lists (docs/spec/w2wfp.md 18.2): list n is key 0x8012 + n, 16 of them
#define CODEPLUG_KEY_W2_SCANLIST	0x8012u	// bytes: scan list n (0x8012-0x8021): its channels, priority channels, revert channel and timing
#define CODEPLUG_SCANLIST_HDR		17u	// the fields before a scan list's name: the channels follow them (w2wfp.md 18.2)
#define CODEPLUG_KEY_W2_SCAN_RESUME	0x8023u	// uint: W2WFP scan resume after transmit, s (0 off; absent: 5)
#define CODEPLUG_KEY_W2_SCAN_SHOW	0x8024u	// enum: W2WFP scan display, 0 static (the start channel), 1 each channel
#define CODEPLUG_KEY_W2_CONTACT_MODE	0x8025u	// bytes: W2WFP contact n's mode in bits 2(n-1)..+1: 0 any, 1 DMR, 2 NXDN, 3 P25
#define CODEPLUG_KEY_W2_NXDN_ALIAS	0x8026u	// string: W2WFP NXDN alias sent with our calls, Kenwood format, up to 14 characters
#define CODEPLUG_KEY_W2_TALK_CONFIRM	0x8027u	// enum: W2WFP NXDN talk confirmation, 0 off, else on: the LED, the screen outside simple mode (absent: on)
#define CODEPLUG_KEY_W2_STYLE	0x8029u	// enum: W2WFP display style, 0 Standard, 1 Tactical, 2 Modern (w2wfp.md 30)
#define CODEPLUG_KEY_W2_MODE	0x802Au	// enum: W2WFP Bright mode / Dark mode, 0 bright (the light theme), 1 dark (absent: the radio's)
#define CODEPLUG_KEY_W2_UTC_OFF	0x802Bu	// int: W2WFP the clock's hours from UTC, -12..14 (absent: 0)
#define CODEPLUG_KEY_W2_STYLE_EXTRA	0x802Cu	// enum: W2WFP style extras, bit 0 Modern's LAST line, 1 its protocol line, 2 Tactical simple's LAST line, 3 the clock in UTC (Zulu), 4 US daylight saving, 5 European summer time
// W2WFP audio (w2wfp.md 36), each taken when it changes from the value last seen (absent: the radio's own setting)
#define CODEPLUG_KEY_W2_MIC_SENS	0x802Du	// enum: Mic sensitivity, 0 Medium, 1 Low, 2 High
#define CODEPLUG_KEY_W2_MIC_GAIN	0x802Eu	// uint: Mic gain, 0..10 (5 = the board's level)
#define CODEPLUG_KEY_W2_RX_SENS		0x802Fu	// enum: Receive sensitivity, 0 Normal, 1 Medium, 2 Low, 3 Local
#define CODEPLUG_KEY_W2_EQ_RX		0x8030u	// enum: the speaker's EQ style, VOICE_EQ_* 0..5
#define CODEPLUG_KEY_W2_EQ_TX		0x8031u	// enum: the microphone's EQ style, the same
// W2WFP talkgroup and contact folders (w2wfp.md 37): the editor's; the contact records are unchanged
#define CODEPLUG_KEY_W2_FOLDERS		0x8034u	// bytes: the folders (the editor's, the radio doesn't read it)
#define CODEPLUG_KEY_W2_CFOLDER		0x8035u	// bytes: byte n - 1 is contact n's folder + 1 (the editor's)
#define CODEPLUG_KEY_W2_CZONE		0x8036u	// bytes: byte n - 1 is contact n's zone + 1 (the editor's)
#define CODEPLUG_KEY_W2_CCOLOR		0x8038u	// bytes: W2WFP contact colors (w2wfp.md 38): 4 bytes each, the ID (u24) then bit 7 group, bits 0-3 the color
#define CODEPLUG_KEY_W2_CH_CLIST	0x8037u	// bytes: byte n - 1 is channel n's contact list + 1 in bits 0-6, bit 7 private calls
#define CODEPLUG_KEY_W2_TS_AUTO	0x8039u	// bytes: W2WFP channel n's timeslot in bits 2(n-1)..+1: 0 as programmed, 1 Auto, 2 Auto on TS1, 3 Auto on TS2
#define CODEPLUG_KEY_W2_FOLDER_SYS	0x803Au	// bytes: per folder a count, then the Mode/Channel systems it serves + 1 (the editor's)
#define CODEPLUG_KEY_W2_CZONES	0x803Bu	// bytes: per radio contact (u16 LE), a count, then its zones + 1 (the editor's)
#define CODEPLUG_KEY_W2_CONTACT_SYS	0x8028u	// bytes: W2WFP contact n's trunked system, byte n-1: the system's number (1-255), 0 none
#define CODEPLUG_KEY_W2_ZONE_SCAN	0x8022u	// bytes: byte i is zone i's scan list + 1 (0: the zone's own channels)
#define CODEPLUG_KEY_W2_BW	0x800Eu	// bytes: the editor's per-system analog bandwidth (w2wfp.md 15), the radio doesn't read it
#define CODEPLUG_KEY_W2_SCANLISTS	0x800Bu	// bytes: the editor's per-system Group ID Scan list, an RX group list number per system
#define CODEPLUG_KEY_W2_LINKS	0x800Au	// bytes: the editor's linked copies, copy and personality channel numbers (u16 each)
// Open25 (dev46rw): the quick jumps, 4 x (zone index + 1, position in the zone + 1), 0 0 for one not set
#define CODEPLUG_KEY_O25_JUMPS	0x8100u
// Open25 (dev47rw): the boot picture: 1, width, height, 3 x RGB565 LE, then rows of color << 6 | (run - 1)
#define CODEPLUG_KEY_O25_BOOT	0x8101u
// Open25 (dev59rw): the pager frequencies the user typed, a record of u32 LE: Pager RX Hz, RX baud, Pager TX Hz, TX baud
// (dev60rw appends the POCSAG range scan's first and last Hz)
// (0: the build's default for that one)
#define CODEPLUG_KEY_O25_PAGER	0x8102u
#define CODEPLUG_KEY_W2_SPLASH	0x8005u	// enum: the start screen, 0 W2WFP RadioWorks (RadioFoundry's on a build without the logo), 1 the owner's (the boot text large, no logo), 2 RadioFoundry
#define CODEPLUG_KEY_W2_AUTO_LOCK	0x8003u	// uint: lock the keys after this many s without a key press, 0 = never (max 3600)
#define CODEPLUG_KEY_SIG_IDLE	0x0009u		// record: ... of a reception's end

// Key families (record lists): record n is base + n (docs/spec/channel-modes.md 3). Every range is reserved whole,
// so a later mode never renumbers
#define CODEPLUG_KEY_SYSTEM	0x0100u		// system records (0x0100-0x01FF)
#define CODEPLUG_KEY_SYS_CHAN	0x0200u		// system entries: sites, channels, plan rows (0x0200-0x02FF)
#define CODEPLUG_KEY_SYS_KEY	0x0300u		// a system's own secret, key = 0x0300 + system (0x0300-0x03FF)
#define CODEPLUG_KEY_CH_TAG	0x0400u		// channel tags, 0x0400 + channel - 1 (0x0400-0x07FF)
#define CODEPLUG_KEY_MODE_SET	0x0A00u		// a kind's radio-wide record, key = 0x0A00 + kind (0x0A00-0x0AFF)
#define CODEPLUG_KEY_TARGET	0x1000u		// call targets the contact record can't hold (0x1000-0x17FF)
#define CODEPLUG_KEY_TLIST	0x1800u		// receive lists of call targets (0x1800-0x18FF)
#define CODEPLUG_KEY_TRAFFIC	0x1900u		// traffic keys, each a system's (0x1900-0x1CFF)
#define CODEPLUG_KEY_ZONE_TAG	0x1D00u		// reserved: per-zone mode records, 0x1D00 + zone (0x1D00-0x1DFF)

// How a key's value is encoded (docs/spec/codeplug-settings.md 3.1): the encoding, never a width. A type is never
// redefined, only grown by appending bytes
enum {
	CODEPLUG_T_UINT,	// little endian, 1-8 bytes, a shorter value zero-extends
	CODEPLUG_T_INT,		// the same, sign-extending from the stored length
	CODEPLUG_T_BOOL,
	CODEPLUG_T_ENUM,	// a small uint, values only appended
	CODEPLUG_T_ID,		// a uint DMR ID, above CODEPLUG_DMR_ID_MAX reads as absent
	CODEPLUG_T_STRING,	// the bytes of the value, no terminator
	CODEPLUG_T_RECORD,	// fixed fields in order, grown by appending: settings that are only valid together
	CODEPLUG_T_LIST,	// a key family: one key per record (3)
};

typedef enum {
	CODEPLUG_KV_EMPTY,	// no area (erased, or no flash map): no key is present
	CODEPLUG_KV_VALID,
	CODEPLUG_KV_BAD,	// something there that isn't a valid area (version 0 too): read as empty, a write starts a new one
	CODEPLUG_KV_NEWER,	// our magic with a later version: read as empty and never written
} codeplug_kv_state_t;

// The value's length (at most max bytes are copied to buf), or -1 when the key is absent or the area isn't valid. Each
// call checks the whole area: to read several keys, walk them with codeplug_kv_next
int codeplug_kv_get(uint16_t key, void *buf, uint16_t max);
// W2WFP: the value from offset bytes on (its length from there, at most max bytes copied), or -1 when the key is
// absent or the area isn't valid. A long value read in pieces: the scan lists (w2wfp.md 18.2) are walked a chunk at a
// time rather than held whole. Checks the whole area as codeplug_kv_get does, so a caller reading a run of entries
// reads a chunk of them at once
int codeplug_kv_get_at(uint16_t key, uint16_t offset, void *buf, uint16_t max);
// A value that is a DMR ID: false when absent, empty, not a scalar or above CODEPLUG_DMR_ID_MAX (as if absent)
bool codeplug_kv_get_id(uint16_t key, uint32_t *id);

// A scalar's widest value (docs/spec/codeplug-settings.md 3.1); a reader gives codeplug_kv_next a buffer of this size
#define CODEPLUG_KV_SCALAR	8

// A uint from a value already read: v holds its first min(n, CODEPLUG_KV_SCALAR) bytes, n its length (from
// codeplug_kv_next). A shorter value zero-extends. False, as if the key were absent, for a value this reader can't
// hold: empty, longer than a scalar or past 32 bits
static inline bool codeplug_kv_uint(const uint8_t *v, int n, uint32_t *x)
{
	uint32_t u = 0;
	if (n < 1 || n > CODEPLUG_KV_SCALAR) {
		return false;
	}
	for (int i = 0; i < n; i++) {
		if (i < 4) {
			u |= (uint32_t)v[i] << (8 * i);
		} else if (v[i] != 0) {
			return false;
		}
	}
	*x = u;
	return true;
}

// The same for an int: a shorter value sign-extends from its stored length
static inline bool codeplug_kv_int(const uint8_t *v, int n, int32_t *x)
{
	if (n < 1 || n > CODEPLUG_KV_SCALAR) {
		return false;
	}
	uint8_t fill = (v[n - 1] & 0x80u) != 0 ? 0xFFu : 0u;
	uint32_t u = 0;
	for (int i = 0; i < 4; i++) {
		u |= (uint32_t)(i < n ? v[i] : fill) << (8 * i);
	}
	for (int i = 4; i < n; i++) {
		if (v[i] != fill) {
			return false;
		}
	}
	if (n > 4 && ((u >> 31) != 0) != (fill != 0)) {
		return false;	// past 32 bits
	}
	*x = (int32_t)u;
	return true;
}

// The same for a DMR ID: above CODEPLUG_DMR_ID_MAX reads as absent too
static inline bool codeplug_kv_id(const uint8_t *v, int n, uint32_t *id)
{
	uint32_t x;
	if (!codeplug_kv_uint(v, n, &x) || x > CODEPLUG_DMR_ID_MAX) {
		return false;
	}
	*id = x;
	return true;
}

// A walk over the entries with keys lo..hi, in the area's order, a later entry of a key skipped (the first counts). The
// area is checked whole once, at the first codeplug_kv_next; each later call reads only its header again, and the walk
// ends if the area changed under it. On the caller's stack, set up by codeplug_kv_begin
typedef struct {
	uint32_t crc;		// the header as checked: data CRC, data length, header length (0 until checked)
	uint16_t len;
	uint8_t hdr;
	uint8_t done;
	uint16_t at;		// the next entry, from the data's start
	uint16_t first;		// the first entry in range (CODEPLUG_KV_NONE: none yet), where a duplicate check starts
	uint16_t lo, hi;
	uint8_t sec;		// 0 the first area, 1 its continuation
	uint8_t any0;		// the first area had keys in range: a continuation's entry of one of them is skipped
	uint16_t len0;		// the first area's data length and where its data starts in flash, for that check
	uint32_t data0;
} codeplug_kv_cursor_t;
#define CODEPLUG_KV_NONE	0xFFFFu
void codeplug_kv_begin(codeplug_kv_cursor_t *c, uint16_t lo, uint16_t hi);
// The next entry in range: its key in *key, its value's length (at most max bytes copied to buf); -1 at the end, when
// the area isn't valid or changed since the walk began. max 0 (buf may be NULL) walks the keys only
int codeplug_kv_next(codeplug_kv_cursor_t *c, uint16_t *key, void *buf, uint16_t max);

// One change of a batch (codeplug_kv_write): set key to len bytes at value, or with len CODEPLUG_KV_REMOVE remove it.
// len | CODEPLUG_KV_HEAD sets the first len bytes and keeps what the stored value has after them: a record's fields
// from a writer that knows fewer than the value holds (docs/spec/codeplug-settings.md 4). A scalar is set whole
#define CODEPLUG_KV_REMOVE	0xFFFFu		// longer than any value can be
#define CODEPLUG_KV_HEAD	0x8000u		// a flag in len; a value is at most a sector
typedef struct {
	uint16_t key;
	uint16_t len;
	const void *value;
} codeplug_kv_op_t;
// Apply n sets and removes in order, then write the area in one journaled sector rewrite (through the shared sector
// buffer) and bump codeplug_kv_serial(). All or nothing: false, and nothing written, if any op doesn't fit, names key 0 or
// 0xFFFF, while a CPS session holds the buffer, when the storage region isn't ours or the area is CODEPLUG_KV_NEWER.
// A batch that changes nothing (a key set to the value it has, an absent key removed) is true with no write
bool codeplug_kv_write(const codeplug_kv_op_t *ops, uint8_t n);
bool codeplug_kv_set(uint16_t key, const void *value, uint16_t len);
bool codeplug_kv_set_u32(uint16_t key, uint32_t value);
bool codeplug_kv_remove(uint16_t key);
// The state of an area held whole in RAM (a STORAGE_SECTOR), as a reader would find it in flash. No lock
codeplug_kv_state_t codeplug_kv_check(const uint8_t *sector);
// A raw write of sector (STORAGE_SECTOR bytes) at flash address addr, for every path that commits the EEPROM image's
// sectors (CPS shim, fast CPS, TFTP): the sector is written through the journal unless codeplug_kv_keep says the
// radio's stays, which counts as written. False only when the write failed
bool codeplug_kv_commit(uint32_t addr, const uint8_t *sector);
// Whether a raw write of sector (STORAGE_SECTOR bytes) at flash address addr must leave the radio's sector as it is
// (docs/spec/codeplug-settings.md 6): addr is the area's sector and the radio's area is CODEPLUG_KV_NEWER, or
// CODEPLUG_KV_VALID while sector isn't, so a file without the area never erases the radio's keys
bool codeplug_kv_keep(uint32_t addr, const uint8_t *sector);
// Moves on whenever the keys may read differently: a write through codeplug_kv_write, and every change of
// codeplug_serial() (a raw write of the sector by a CPS or TFTP commit, another firmware's codeplug found, accepted or
// replaced). The one thing an owner of keyed settings watches. A key written moves only this, so the radio core
// takes the new values without the whole codeplug's reload
uint8_t codeplug_kv_serial(void);

// For the debug link: the area's state, its data length and how many entries it holds (0 unless valid)
codeplug_kv_state_t codeplug_kv_info(uint16_t *length, uint16_t *entries);

#endif
