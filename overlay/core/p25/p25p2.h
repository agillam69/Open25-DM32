// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Open25-DM32 Authors
// P25 Phase 2 (two-slot TDMA, TIA-102.BBAC) outbound: the burst's fields and codes, receive only
// (docs/p25-phase2.md). Pure: no state but what the caller passes.
//
// A slot is 180 dibits (30 ms at 6000 symbols/s); 12 slots are a superframe (360 ms). Dibits 0-19 are the ISCH
// (S-ISCH, the sync, or I-ISCH, the slot's place); 20-179 the burst, whose DUID sits at 20, 57, 142 and 179.
// Dibits are held one per byte (0-3, first bit in bit 1) in air order.
#ifndef P25P2_H
#define P25P2_H

#include <stdbool.h>
#include <stdint.h>

#define P25P2_SLOT_SYMS		180
#define P25P2_ISCH_SYMS		20
#define P25P2_SF_SLOTS		12
#define P25P2_SF_BITS		(P25P2_SF_SLOTS * 2 * P25P2_SLOT_SYMS)	// 4320 scrambling bits a superframe
#define P25P2_SYNC		0x575D57F7FFull				// the S-ISCH: outer symbols only, balanced
#define P25P2_SYNC_MAX_ERRS	4					// bits off and still the sync

// DUIDs (the burst types)
#define P25P2_DUID_4V		0	// four voice frames, scrambled
#define P25P2_DUID_SACCH	3	// slow MAC, scrambled
#define P25P2_DUID_LCCH_S	4	// logical control channel, scrambled
#define P25P2_DUID_2V		6	// two voice frames and the encryption sync, scrambled
#define P25P2_DUID_FACCH	9	// fast MAC (in a voice slot), scrambled
#define P25P2_DUID_SACCH_U	12	// ... not scrambled
#define P25P2_DUID_LCCH		13
#define P25P2_DUID_FACCH_U	15

// MAC PDU opcodes (the first byte's top three bits) and sizes
#define P25P2_MAC_SIGNAL	0
#define P25P2_MAC_PTT		1	// a call starts: MI, algorithm, key, source, group
#define P25P2_MAC_END_PTT	2	// the talker let go
#define P25P2_MAC_IDLE		3	// nothing on the slot
#define P25P2_MAC_ACTIVE	4	// a call goes on
#define P25P2_MAC_HANGTIME	6	// a call's hang time
#define P25P2_MAC_BYTES		23	// the most a MAC PDU holds (LCCH: 180 bits with its CRC)
#define P25P2_ALG_CLEAR		0x80

#define P25P2_AMBE_BYTES	9	// a 72-bit voice frame, as DMR's (core/dmr/ambe/ambeFec.h)

// The ISCH of a slot. Returns the bits corrected (0-7), or -1 when it is neither the sync nor an I-ISCH
typedef struct {
	bool sync;		// S-ISCH
	uint8_t loc;		// I-ISCH: which four-slot group of the superframe (0-2)
	uint8_t count;		// I-ISCH: the superframe's count (0-3)
	bool first;		// I-ISCH: the first-burst flag
} p25p2_isch_t;
int p25p2_isch(const uint8_t dib[P25P2_ISCH_SYMS], p25p2_isch_t *out);

// The DUID of a slot's burst: 0-15, or -1 when more than one bit is off (*errs: bits corrected)
int p25p2_duid(const uint8_t dib[P25P2_SLOT_SYMS], uint8_t *errs);

// Superframe slot p's logical channel (0 or 1)
static inline uint8_t p25p2_slot_chan(uint8_t p)
{
	return (uint8_t)((p == 10 || (p < 10 && (p & 1))) ? 1 : 0);
}

// The superframe's 4320 scrambling bits (first bit in bit 7 of mask[0]) for a system's WACN, system ID and NAC
void p25p2_mask(uint8_t mask[P25P2_SF_BITS / 8], uint32_t wacn, uint16_t sysid, uint16_t nac);
// Undo the scrambling of the burst of superframe slot p (dibits 20-179 but the DUID's, in place; the same scrambles)
void p25p2_descramble(uint8_t dib[P25P2_SLOT_SYMS], const uint8_t mask[P25P2_SF_BITS / 8], uint8_t p);

// Voice frame n (0-3 of a 4V burst, 0-1 of a 2V) as the 9-byte air frame the DMR voice path takes
void p25p2_voice(const uint8_t dib[P25P2_SLOT_SYMS], uint8_t n, uint8_t frame[P25P2_AMBE_BYTES]);

// A FACCH, SACCH or LCCH (by duid) burst's MAC PDU, first bit in bit 7 of pdu[0]; *len its bytes (18 FACCH, 21 SACCH,
// 23 LCCH with the CRC's two). Returns the RS symbols changed (the punctured parity's included), -1 when the RS code
// fails, -2 when the CRC does
int p25p2_mac(const uint8_t dib[P25P2_SLOT_SYMS], uint8_t duid, uint8_t pdu[P25P2_MAC_BYTES], uint8_t *len);

static inline uint8_t p25p2_mac_opcode(const uint8_t *pdu) { return (uint8_t)(pdu[0] >> 5); }
static inline uint8_t p25p2_mac_offset(const uint8_t *pdu) { return (uint8_t)((pdu[0] >> 2) & 7); }

// MAC_PTT's fields
typedef struct {
	uint8_t algid;
	uint16_t keyid;
	uint32_t src;
	uint16_t group;
} p25p2_ptt_t;
void p25p2_ptt(const uint8_t *pdu, p25p2_ptt_t *out);

// Checks (exported for the tests): CRC-12 of n bits followed by its 12, and the LCCH's CRC-16 over all 180
bool p25p2_crc12_ok(const uint8_t *bits_msb, uint16_t n);
bool p25p2_crc16_ok(const uint8_t *bits_msb, uint16_t n);

#endif
