// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Open25-DM32 Authors
// P25 Phase 2 call on one logical channel (docs/p25-phase2.md 2): the receiver's slots in (p25p2_rx.h), our
// channel's voice frames and MAC PDUs out. Pure; receive only.
#ifndef P25P2_CALL_H
#define P25P2_CALL_H

#include <stdbool.h>
#include <stdint.h>

#include "p25p2.h"

typedef struct {
	// A voice frame of our channel, 72 bits as DMR's (core/dmr/ambe); not called while the call is encrypted
	void (*voice)(const uint8_t frame[P25P2_AMBE_BYTES], void *ctx);
	// A MAC PDU of our channel that passed its CRC (FACCH, SACCH)
	void (*mac)(const uint8_t *pdu, uint8_t len, void *ctx);
	void *ctx;
} p25p2_call_hooks_t;

typedef struct {
	uint32_t ours;		// slots of our channel
	uint32_t others;	// slots of the other channel, or of no known place
	uint32_t duid_bad;
	uint32_t duid_guess;	// Open25 (dev67rw): ... of them taken as the voice burst the place carried a superframe ago
	uint32_t v4, v2;	// voice bursts
	uint32_t frames;	// voice frames handed out
	uint32_t enc_frames;	// ... held back: encrypted
	uint32_t mac_ok, mac_rs, mac_crc;
	uint32_t ptt, end, idle, active, hang;
	uint8_t last_op;	// the last MAC opcode (0xFF none)
	uint8_t algid;		// MAC_PTT's algorithm (P25P2_ALG_CLEAR until one says otherwise)
} p25p2_call_stats_t;

typedef struct {
	const p25p2_call_hooks_t *hooks;
	uint8_t chan;			// 0 or 1
	bool enc;			// MAC_PTT named an algorithm other than clear
	uint8_t mask[P25P2_SF_BITS / 8];
	uint8_t dib[P25P2_SLOT_SYMS];
	// Open25 (dev67rw): the DUID last read at each superframe place (0xFF none), and our slots since the last voice
	// burst read: a burst whose DUID is lost in the middle of a call is played as the voice it most likely is
	uint8_t seen[P25P2_SF_SLOTS];
	uint8_t voice_age;
	p25p2_call_stats_t st;
} p25p2_call_t;

// chan: the grant's slot; wacn, sysid, nac: the system's (the scrambling's seed)
void p25p2_call_init(p25p2_call_t *c, const p25p2_call_hooks_t *hooks, uint8_t chan, uint32_t wacn, uint16_t sysid,
		     uint16_t nac);
// A slot from the receiver (p25p2_rx_hooks_t.slot)
// Open25 (dev67rw): isch_errs, the slot's ISCH as the receiver read it (-1 not read): a lost DUID is guessed only
// where the ISCH says the signal is there
void p25p2_call_slot(p25p2_call_t *c, const uint8_t dib[P25P2_SLOT_SYMS], uint8_t pos, int8_t isch_errs);

#endif
