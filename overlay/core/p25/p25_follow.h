// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// Copyright (c) 2026 Open25-DM32 Authors
// A P25 trunking follower (docs/spec/p25-trunking.md): it hunts for a system's control channel, holds it while its
// signaling decodes, and follows voice channel grants for the talk groups it is given, handing the voice channel to
// the conventional call layer (p25_engine.h) and coming back when the call ends. With the transmit side on
// (P25_FOLLOW_TX) it also registers, affiliates to its talk group and asks for a voice channel when PTT is pressed
// (docs/spec/p25-trunking.md 5). Build switch CONFIG_P25_TRUNK.
//
// Pure: no RTOS call, no blocking, no transmitter of its own. Time comes in as a millisecond tick on every call;
// tuning and inbound blocks go out through the caller's hooks. All calls come from one task (the provider's, where units arrive, is
// the natural one; tick it from there too), or under one lock. The state is one structure the caller places.
#ifndef RFOUNDRY_P25_FOLLOW_H
#define RFOUNDRY_P25_FOLLOW_H

#include <stdbool.h>
#include <stdint.h>

#include "p25_tsbk.h"
#include "fec/rx_seen.h"

#define P25_FOLLOW_WACN_ANY	0xFFFFFFu	// any value over 20 bits
#define P25_FOLLOW_SYSID_ANY	0xFFFFu		// any value over 12 bits
#define P25_FOLLOW_IDENS	16
#define P25_FOLLOW_CC_MAX	64	// Open25: control channels a configuration programs at most (P25_CP_CTL_MAX)
#define P25_FOLLOW_LEARN	4		// control channels learned off air (secondary, adjacent sites)

// Timers, ms
#define P25_FOLLOW_DWELL_MS	600	// a control channel candidate with nothing decoded: the next
#define P25_FOLLOW_ID_MS	4000	// ... with signaling but not yet the system's identity
#define P25_FOLLOW_CC_LOST_MS	4000	// nothing decoded on the control channel held: hunt again (4 s rides out simulcast error bursts)
#define P25_FOLLOW_BACKOFF_MS	2000	// after a pass with no control channel, the wait on the first, doubled each pass
#define P25_FOLLOW_BACKOFF_MAX	30000
#define P25_FOLLOW_SITE_DWELL_MS 2500	// Open25 site scan: idle this long on a site, then the next one heard
// Open25 (dev23) site preference: a site where a call was followed is kept while calls come (KEEP), and stays "good" a
// while (GOOD): a scan goes back to the good site heard last first, and dwells there longer
#define P25_FOLLOW_SITE_KEEP_MS		90000
#define P25_FOLLOW_SITE_GOOD_MS		600000
#define P25_FOLLOW_SITE_GOOD_DWELL_MS	20000
#define P25_FOLLOW_GOOD_SITES		4
#define P25_FOLLOW_SITE_PROBE_MS 1500	// ... a site scan move's candidate gets this long to answer (a hunt's: DWELL)
#define P25_FOLLOW_SITE_EXPLORE	4	// ... every this many moves, one control channel not heard yet instead
#define P25_FOLLOW_REJOIN_MS	1500	// after a call's terminator, its updates are not followed again for this long
#define P25_FOLLOW_DEAD_MS	15000	// Open25: a voice channel where a follow heard nothing of the site: its grants skipped
#define P25_FOLLOW_P2_LOCK_MS	2500	// Open25: a Phase 2 follow's time to lock and hear its slot before voice is lost
#define P25_FOLLOW_P2_HOLD_MS	2000	// Open25 (dev67rw): ... and once heard: a fade inside the call is ridden out
#define P25_FOLLOW_P2_DEAD_MS	60000	// Open25: a talk group whose Phase 2 call gave nothing here: its TDMA grants skipped
#define P25_FOLLOW_REPLY_HANG_MS 1500	// W2WFP: a group call's simple terminator: stay this long for the reply on the same channel
#define P25_FOLLOW_PROBE_MS	400	// W2WFP: an update of a call just left: a look at its channel this long for voice
#define P25_FOLLOW_PROBE_GAP_MS	300	// ... and after a look that found none, the next no sooner than this
#define P25_FOLLOW_VOICE_LOST_MS 1000	// defaults for the cfg's 0
#define P25_FOLLOW_CALL_MAX_MS	120000

// p25_follow_cfg_t.flags
#define P25_FOLLOW_SKIP_ENC	0x01	// grants and calls marked encrypted are not followed
#define P25_FOLLOW_PLAN_ONLY	0x02	// only the programmed identifier plan: identifiers off air are not learned
#define P25_FOLLOW_ALL_GROUPS	0x04	// every talk group of the system
#define P25_FOLLOW_NO_UNIT	0x08	// unit to unit calls to or from unit_id are not followed
#define P25_FOLLOW_TX		0x10	// the transmit side: register, affiliate, ask for voice channels (unit_id set)
#define P25_FOLLOW_NO_REG	0x20	// ... without registering or affiliating: PTT asks at once
#define P25_FOLLOW_SITE_SCAN	0x200	// Open25: idle on a site, move to the next one heard (receive only; was 0x40, now
					// RadioWorks' BAD_CRC: a runtime flag only, never stored)
#define P25_FOLLOW_PHASE2	0x100	// grants on two-slot (TDMA) channels are followed: the caller receives Phase 2
#define P25_FOLLOW_BLOCKED	0x80	// a blocked system was heard here before: the transmit side starts blocked
#define P25_FOLLOW_BAD_CRC	0x40	// the channel's Accept invalid CRC: a block that fails its CRC is taken when the
					// same block failed lately, and the transmit side waits while the last one taken
					// failed (view.unverified)

// Access timers, ms (docs/spec/p25-trunking.md 5)
#define P25_ACC_SITE_MS		2000	// system verified, site's identity not heard yet: register anyway
#define P25_ACC_ANSWER_MS	1000	// an inbound block without an answer: sent again
#define P25_ACC_TRIES		3	// sends of one request
#define P25_ACC_GAP_MS		100	// a resend waits this much plus up to P25_ACC_GAP_MS x 3 at random
#define P25_ACC_BUSY_MS		20	// the inbound channel busy: look again after this plus up to 3 times it
#define P25_ACC_RETRY_MS	10000	// registration unanswered: the wait before the next round, doubled each round
#define P25_ACC_RETRY_MAX	60000
#define P25_ACC_QUEUE_MS	10000	// a queued voice request: the longest wait for its grant
#define P25_ACC_TALK_MAX_MS	(P25_FOLLOW_CALL_MAX_MS + 10000)	// on our voice channel at most without the end

// A control channel to hunt: its receive frequency, or its channel number through the identifier table
typedef struct {
	uint32_t hz;		// 0: from chan
	uint32_t tx_hz;		// the inbound frequency; 0: hz (or chan's) plus the identifier's transmit offset
	uint16_t chan;		// identifier << 12 | channel; 0 none
	uint8_t site;		// for the view (0xFF none)
} p25_follow_cc_t;

// A programmed channel identifier
typedef struct {
	uint32_t base_hz;
	uint32_t spacing_hz;	// a multiple of 5 Hz, at most 327675
	int32_t tx_off_hz;	// the subscriber's transmit frequency minus its receive frequency
	uint8_t slots;		// channels per carrier (TDMA), 0 or 1 = FDMA
	bool tdma;		// two-slot: grants on it are followed only with P25_FOLLOW_PHASE2
} p25_follow_iden_t;

typedef struct {
	uint32_t wacn;		// P25_FOLLOW_WACN_ANY: any
	uint16_t sysid;		// P25_FOLLOW_SYSID_ANY: any
	uint16_t nac;		// of the control channel; P25_NAC_ANY: any
	uint16_t flags;		// P25_FOLLOW_*
	uint32_t unit_id;	// ours; 0 none
	uint16_t talk_group;	// 0 none
	uint8_t ngroups;	// more talk groups followed
	const uint16_t *groups;
	uint8_t ncc;		// control channels in hunt order, the first the primary
	const p25_follow_cc_t *cc;
	uint16_t iden_set;	// bit n: iden[n] is programmed
	const p25_follow_iden_t *iden;	// P25_FOLLOW_IDENS entries when iden_set
	uint32_t hold_ms;	// after a followed group call, only its talk group is followed for this long; 0 none
	uint32_t voice_lost_ms;	// no voice for this long on a voice channel: back; 0 default
	uint32_t call_max_ms;	// on a voice channel at most; 0 default
	uint32_t fallback_ms;	// no control channel for this long: the fallback hook; 0 never
	uint32_t linger_ms;	// Open25: after a group call's terminator, stay on its voice channel this long for the
				// next transmission (a conversation keeps its channel); 0: back at once
	const struct p25_follow_mem_s *mem;	// Open25 (dev25): what a last visit learned (p25_follow_memory), NULL none
	// Open25 (dev25): talk groups locked out (never followed, Follow all included: 0 entries are free), and a talk
	// group held (only it, or a patch carrying it, is followed while *hold_only isn't 0). The caller's, changed by
	// other tasks while the follower runs: each entry is one 16-bit store
	const volatile uint16_t *lockout;
	uint8_t nlockout;
	const volatile uint16_t *hold_only;
	int16_t roam_dbm;		// Open25 (dev32): site scan stays on a control channel heard at or above this (dBm); 0 no level
} p25_follow_cfg_t;

// Open25 (dev25): what the follower learned of a system on one visit, carried to the next one on the same channel
// (a zone scan comes back to a trunked channel every pass): the control channel that answered last, hunted first and
// taken on its first block of the system's NAC (its identity was verified then), and the good sites
typedef struct p25_follow_mem_s {
	uint8_t good;		// cfg.cc index, 0xFF none
	uint16_t nac;		// the NAC it had; 0 (dev27): good is only where an unanswered hunt got to
	uint32_t t;		// when it was learned (0: nothing)
	struct { uint32_t hz, t; } sites[P25_FOLLOW_GOOD_SITES];
} p25_follow_mem_t;
#define P25_FOLLOW_MEM_MS	600000	// a memory older than this isn't trusted for the identity (it still orders the hunt)

// Tune: a control channel (id 0), a group call (id = talk group), a unit to unit call (id = the called unit), or the
// voice channel granted to us (id = talk group; view.talk_hz is where we transmit)
enum { P25_FOLLOW_TUNE_CONTROL, P25_FOLLOW_TUNE_GROUP, P25_FOLLOW_TUNE_UNIT, P25_FOLLOW_TUNE_TALK };

typedef struct {
	// Retune the receiver to hz. Units still in the pipe are of the old channel: call p25_follow_retuned once the
	// receiver is on the new one (from inside the hook too, if the caller retunes at once). On a voice channel the
	// caller sets the engine's selective squelch to id for a group call
	void (*tune)(uint32_t hz, uint8_t what, uint32_t id, void *ctx);
	// No control channel for cfg.fallback_ms: the caller may move to its fallback channel (once per loss)
	void (*fallback)(void *ctx);
	// Send blk (a sealed inbound block) on hz, the control channel's inbound frequency, as soon as it can, then
	// receive on the control channel again. False: it can't transmit now (counted; the request is sent again later)
	bool (*send)(uint32_t hz, const uint8_t blk[P25_TSBK_BYTES], void *ctx);
} p25_follow_hooks_t;

enum { P25_FOLLOW_OFF, P25_FOLLOW_HUNT, P25_FOLLOW_CONTROL, P25_FOLLOW_VOICE };
#define P25_FOLLOW_SLOT_NONE	0xFF
// Why the last grant we wanted was not followed
enum {
	P25_REFUSE_NONE,
	P25_REFUSE_ENC,		// encrypted, and cfg says skip
	P25_REFUSE_TDMA,	// a two-slot (TDMA) voice channel, and no P25_FOLLOW_PHASE2 (or no slot count)
	P25_REFUSE_NO_IDEN,	// its channel identifier is not known (yet)
	P25_REFUSE_DEAD,	// Open25: its voice channel was dead here a moment ago (P25_FOLLOW_DEAD_MS)
};
// Registration and affiliation (view.reg)
enum {
	P25_REG_OFF,		// the transmit side is off, or P25_FOLLOW_NO_REG
	P25_REG_IDLE,		// to register once a control channel is held
	P25_REG_WAIT,		// registration sent, waiting for the answer
	P25_REG_AFF,		// registered; affiliation sent, waiting
	P25_REG_READY,		// registered and affiliated (or no group to affiliate)
	P25_REG_DENIED,		// the system denied or refused registration or affiliation (deny_* say why)
	P25_REG_RETRY,		// no answer, or a failure: tried again later
	P25_REG_NO_TX,		// no inbound frequency for this control channel
	P25_REG_BLOCKED,	// a blocked WACN or system ID: nothing is sent until the follower restarts
};
// A voice request (view.req)
enum {
	P25_REQ_IDLE,
	P25_REQ_WAIT,		// sent (or to be sent), waiting for the grant
	P25_REQ_QUEUED,		// the system queued it
	P25_REQ_TALK,		// granted: on our voice channel
	P25_REQ_DENIED,		// denied (deny_* say why)
	P25_REQ_TIMEOUT,	// no answer, or queued too long
	P25_REQ_NO_CHAN,	// granted on a channel we can't use (unknown identifier, TDMA, no transmit frequency)
};
// p25_follow_can_talk. OFF also while view.unverified (P25_FOLLOW_BAD_CRC)
enum { P25_TALK_OK, P25_TALK_OFF, P25_TALK_NO_CC, P25_TALK_NOT_REG, P25_TALK_BLOCKED };

typedef struct {
	uint8_t state;		// P25_FOLLOW_*
	uint8_t cc;		// the control channel tried or held: index into cfg.cc, then the learned ones; 0xFF none
	bool fallback;		// the fallback was reported for this loss
	uint8_t refused;	// P25_REFUSE_* of the last grant not followed
	uint16_t refused_tg;
	uint16_t nac;		// of the control channel held
	uint32_t wacn;		// 0xFFFFFFFF until heard
	uint16_t sysid;		// 0xFFFF until heard
	uint8_t rfss, site;	// 0xFF until heard
	uint32_t cc_hz, voice_hz;
	uint8_t voice_slot;	// the voice channel's TDMA slot (0, 1), P25_FOLLOW_SLOT_NONE on an FDMA one
	uint8_t voice_slots;	// ... and its carrier's slot count (1: FDMA)
	// The call followed (now, or last)
	bool unit_call, enc;
	uint16_t tg;
	uint32_t src, dst;
	uint16_t idens;		// bit n: identifier n known (programmed or learned)
	uint8_t learned;	// control channels learned
	uint8_t mbt_op;		// the last multi-block trunking opcode
	uint32_t blocks, crc_fail;
	bool sys_ok;		// a network status broadcast verified the control channel held: nothing is sent before
	uint16_t crc_taken;	// blocks taken with a failed CRC (P25_FOLLOW_BAD_CRC)
	bool unverified;	// ... and the last block taken was one
	uint16_t mfr, mbt, pdu_other, grants, follows, enc_skip, tdma, no_iden, wrong_sys, hunts, cc_lost, voice_lost,
		 wrong_call;
	uint16_t mbt_grants;	// Open25 (dev67rw): explicit (multi-block) group voice grants taken
	uint16_t scans;		// Open25: site scan moves
	uint8_t heard;		// Open25: control channels heard (site scan's candidates)
	uint8_t op[P25_OPCODES];	// blocks of the standard's table by opcode (saturating at 255)
	// The transmit side
	uint8_t reg, req;	// P25_REG_*, P25_REQ_*
	uint8_t deny_svc;	// the last denial: the opcode of the request it answered (0xFF none)
	uint8_t deny_reason;	// ... its reason code (a registration's or affiliation's: its answer value)
	uint16_t aff_tg;	// the talk group affiliated, 0 none
	uint32_t talk_hz;	// our voice channel's transmit frequency
	uint8_t reg_tx, reg_ok, aff_tx, aff_ok, req_tx, req_grant, denials, queued, timeouts, send_fail, inb_busy;
} p25_follow_view_t;

typedef struct {
	uint32_t base_hz;
	uint16_t spacing5;	// x 5 Hz
	int16_t tx_off;		// x 250 kHz, or with IDEN_OFF_STEP x the spacing
	uint8_t slots;
	uint8_t flags;		// IDEN_xxx in p25_follow.c
} p25_follow_iden_e;

// The transmit side's state
typedef struct {
	uint32_t t_next;	// the pending block goes at or after this
	uint32_t t_sent;	// the pending block went (its answer timer), or the queued answer came
	uint32_t t_cc;		// the control channel was taken
	uint32_t backoff;	// registration rounds, ms
	uint32_t rng;
	uint8_t pend;		// the inbound opcode waiting to go or for its answer, 0xFF none
	uint8_t tries;
	bool sent;		// pend went: waiting for its answer
	bool heard;		// a block decoded since the last tune
	bool site_heard;	// the site's identity heard on the control channel held
	bool busy;		// the last outbound status symbol said the inbound channel is busy
	bool ptt;		// PTT is held
	bool blocked;		// a blocked system heard or programmed: silent until p25_follow_begin
	uint16_t talk_ch;	// our granted channel
	uint16_t cc_chan;	// the control channel's own number, from its broadcasts
	uint8_t reg_rfss, reg_site;	// where registration was accepted
	uint16_t reg_sysid;
} p25_follow_acc_t;

typedef struct {
	const p25_follow_cfg_t *cfg;		// the caller's, kept until p25_follow_end
	const p25_follow_hooks_t *hooks;
	void *ctx;
	uint32_t t_state;	// the step in hand began (a dwell, an identity wait, a backoff)
	uint32_t t_good;	// the last block decoded on the control channel, or the last voice unit
	uint32_t t_nocc;	// no control channel since
	uint32_t t_call;	// on the voice channel since
	uint32_t t_hold;	// the talk group hold began
	uint32_t t_left;	// left a call on its terminator; W2WFP: while tdu_wait, when its simple terminator came
	uint32_t backoff;	// ms
	uint16_t hold_tg, left_tg, left_ch;
	uint16_t learn[P25_FOLLOW_LEARN];
	uint8_t nlearn;
	uint8_t good;		// the last control channel that answered, 0xFF none
	uint8_t trust;		// Open25 (dev25): cfg.mem's control channel, taken on its NAC without the identity wait (0xFF none)
	uint16_t trust_nac;
	uint32_t t_site;	// Open25 site scan: on this site, or idle again, since
	int16_t level_dbm;	// Open25 (dev32): the held control channel's level, smoothed; 0 none
	struct { uint32_t hz, t; } good_sites[P25_FOLLOW_GOOD_SITES];	// Open25 (dev23): control channels where a call was
								// followed, and when (0: none)
	uint32_t heard_bits[(P25_FOLLOW_CC_MAX + P25_FOLLOW_LEARN + 31) / 32];	// control channels that answered
	uint8_t scan_n, explore;	// moves made; the next control channel not heard to try
	uint8_t tried;		// candidates tried in this pass
	uint8_t phase;		// in a hunt: dwell, identity wait, backoff
	bool left_enc;		// left_ch / left_tg is an encrypted call skipped
	// W2WFP, one byte (the follower's size is budgeted):
	bool tdu_wait : 1;	// a group call's simple terminator heard: waiting there for the reply or the release
	bool probe : 1;		// on left_ch for a look (an update of the call just left), no voice yet
	bool probed : 1;	// the last look found none (t_left: when it came back)
	bool tuning;		// a tune was asked: units are of the old channel until p25_follow_retuned
	bool have_id;		// the candidate's system identity matched
	bool site_probe;	// Open25: the candidate is a site scan move's
	bool linger;		// Open25: on the voice channel after a terminator, waiting for the next transmission
	bool voiced;		// Open25: a voice unit of the held site's NAC heard since the follow began
	bool foreign;		// Open25: the last unit on the voice channel was of another NAC (a co-channel site)
	uint16_t dead_ch;	// Open25: a voice channel followed with nothing of the site heard, skipped until
	uint32_t t_dead;	// ... t_dead + P25_FOLLOW_DEAD_MS
	uint16_t p2_dead_tg;	// Open25: ... a talk group whose Phase 2 follow heard nothing, until
	uint32_t t_p2_dead;	// ... t_p2_dead + P25_FOLLOW_P2_DEAD_MS
	uint32_t t_linger;
	volatile uint8_t seq;	// odd while view is written
	p25_follow_acc_t acc;
	rx_seen_t seen;		// P25_FOLLOW_BAD_CRC: blocks that failed their CRC lately
	p25_follow_iden_e iden[P25_FOLLOW_IDENS];
	p25_follow_view_t view;
} p25_follow_t;

// Begin hunting (the first tune is asked from here). cfg and hooks stay the caller's until end
void p25_follow_begin(p25_follow_t *f, const p25_follow_cfg_t *cfg, const p25_follow_hooks_t *hooks, void *ctx,
		      uint32_t now);
void p25_follow_end(p25_follow_t *f);
// Open25 (dev25): what this visit learned, for cfg.mem of the next (before p25_follow_end)
void p25_follow_memory(const p25_follow_t *f, p25_follow_mem_t *out, uint32_t now);
// The receiver is on the frequency of the last tune
void p25_follow_retuned(p25_follow_t *f, uint32_t now);
// A unit the receiver took (p25_engine_hooks_t.rx_unit), and a call's fields (rx_call)
void p25_follow_unit(p25_follow_t *f, const p25_rx_unit_t *u, uint32_t now);
void p25_follow_call(p25_follow_t *f, const p25_call_t *c, uint32_t now);
// On a two-slot voice channel (P25_FOLLOW_PHASE2) the caller's Phase 2 receiver stands in for units and calls: our
// slot carried voice or a MAC PDU of a call going on (the voice timer starts again); MAC_PTT's fields (an encrypted
// call is left with P25_FOLLOW_SKIP_ENC, another talk group's call is left); the call ended (MAC_END_PTT, MAC_IDLE)
void p25_follow_p2_alive(p25_follow_t *f, uint32_t now);
void p25_follow_p2_ptt(p25_follow_t *f, bool clear, uint32_t src, uint16_t group, uint32_t now);
void p25_follow_p2_end(p25_follow_t *f, uint32_t now);
// One block whose CRC held, from a control channel of this NAC (p25_follow_unit calls it for each)
void p25_follow_tsbk(p25_follow_t *f, const uint8_t blk[P25_TSBK_BYTES], uint16_t nac, uint32_t now);
// Timers: call at least every 100 ms
void p25_follow_tick(p25_follow_t *f, uint32_t now);
// Open25 (dev32): the receiver's level (dBm, 0 none) now; the caller's task, as tick
void p25_follow_level(p25_follow_t *f, int16_t dbm, uint32_t now);
// A copy of the view for another task
void p25_follow_view(const p25_follow_t *f, p25_follow_view_t *out);

// ── The transmit side (cfg.flags P25_FOLLOW_TX) ──
// Whether PTT can ask for a voice channel now, from a view: P25_TALK_*
uint8_t p25_follow_can_talk(const p25_follow_view_t *v, uint16_t flags);
// PTT pressed (down) or released. Pressed: a voice request for cfg.talk_group goes out (from the control channel; on
// a voice channel the follower goes back first); its grant to us tunes P25_FOLLOW_TUNE_TALK and sets view.req to
// P25_REQ_TALK. Released before the grant: the request is dropped
void p25_follow_ptt(p25_follow_t *f, bool down, uint32_t now);
// Our transmission on the granted channel ended (its terminator went out, or it was cut): back to the control channel
void p25_follow_talk_end(p25_follow_t *f, uint32_t now);

#endif
