// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// The scan engine (docs/spec/radio-features.md 2): when to move on, where to go next, nuisance delete. No hardware and
// no channel reading here: the radio core (radio_sm.c) tunes, reads the codeplug and tells the engine what it hears.
//
// Phases on each stop: LISTEN (settle, then listen for the dwell time) -> PROBE (a carrier but nothing to stop for
// yet: waiting for the RX tone on FM or a call on DMR; longer while the signal is of the channel's own kind, "sync":
// DMR bursts with its color code) -> HOLD (stopped on a signal) -> RESUME (the signal ended: waiting the resume delay
// before moving on). Resume modes: TIME also moves on after the hold time while the signal
// lasts; CARRIER waits for the signal to end; STOP ends the scan on the first signal.
#ifndef RADIO_SCAN_H
#define RADIO_SCAN_H

#include <stdint.h>
#include <stdbool.h>
#include "codeplug/codeplug.h"

typedef enum { SCAN_OFF, SCAN_ZONE, SCAN_VFO, SCAN_DUAL, SCAN_SMART } scan_kind_t;
typedef enum { SCAN_PH_LISTEN, SCAN_PH_PROBE, SCAN_PH_HOLD, SCAN_PH_RESUME, SCAN_PH_PAUSED } scan_phase_t;
typedef enum { SCAN_RESUME_TIME, SCAN_RESUME_CARRIER, SCAN_RESUME_STOP } scan_resume_t;
typedef enum { SCAN_ACT_NONE, SCAN_ACT_NEXT, SCAN_ACT_STOP } scan_act_t;
// W2WFP scan lists (docs/spec/w2wfp.md 18): where PTT goes during a scan
//
// Selected, Last used and Last called all name a channel the scan is not on now: PTT takes the scan there before it
// keys. Selected + Talkback answers on the channel the scan stopped on when it stopped on a call, and is Selected
// otherwise, as a Kenwood's does
typedef enum {
	SCAN_REVERT_SELECTED,		// the channel the scan started on
	SCAN_REVERT_LAST_CALLED,		// the channel of the last call the scan stopped on
	SCAN_REVERT_LAST_USED,		// the last channel the scan used (a call heard, or PTT): the same as Last called here
	SCAN_REVERT_PRIORITY,		// priority 1, else the channel the scan started on
	SCAN_REVERT_SELECTED_TALKBACK,	// the channel the scan stopped on when it heard a call, else the one it started on
} scan_revert_t;

#define SCAN_SETTLE_MS		50	// readings right after a retune belong to the last stop
#define SCAN_PRI_LISTEN_MS	100	// a look-back check listens this long for a carrier, then it goes back
#define SCAN_LOOKBACK_MS	2000	// a list that names a priority channel and no look-back: checked this often
#define SCAN_PRIORITY_EVERY	2	// with priority on: the start channel again after this many others
#define SCAN_VFO_NUISANCE_MAX	8	// frequencies a VFO scan can skip
#define SCAN_FLOOR_STOPS	8	// the signal strength floor: the lowest reading of the last this many stops

typedef struct {
	uint16_t dwell_ms;	// listen time per stop with nothing heard (from the retune)
	uint16_t probe_ms;	// a carrier without a tone match (FM) or a call (DMR): wait this long for one
	uint16_t sync_ms;	// ... and this long (from the probe's start) once sync was heard on this stop (0 = probe_ms)
	uint16_t carrier_hold_ms;	// a carrier (or sync) heard this recently still counts: DMR direct mode is on air
				// 30 ms in every 60, and the noise reading follows the bursts (0 = only the reading now)
	uint16_t hold_ms;	// TIME: move on after this long on a signal, 0 = never
	uint16_t delay_ms;	// after the signal ends, move on after this long
	uint8_t resume;		// scan_resume_t
	bool priority;		// revisit the start channel (zone scans)
	bool birdie;		// Open25: a steady carrier with nothing to stop for, SCAN_BIRDIE_PROBES sweeps in a row, is
				// left out for SCAN_BIRDIE_SKIP_MS (zone scans of conventional channels; never a trunked stop)
} scan_cfg_t;

typedef struct {
	uint8_t kind;		// scan_kind_t
	uint8_t phase;		// scan_phase_t
	uint32_t phase_ms;	// when the phase began
	uint32_t tuned_ms;	// when the current stop was tuned
	uint32_t heard_ms;	// this stop: the last poll with a carrier or sync (heard: one since the settle)
	bool heard;
	bool synced;		// this stop: sync heard
	scan_cfg_t cfg;
	// Where the scan started (CANCEL goes back there; priority revisits it). Dual watch keeps its two channels
	// in the radio core, which alternates between them on SCAN_ACT_NEXT
	uint16_t origin_pos;
	uint32_t origin_hz;
	bool origin_vfo;
	uint16_t sweep_pos;	// the zone sweep's last position (priority revisits don't move it)
	uint16_t cur_pos;	// Open25: the stop scan_next_pos gave last (0xFFFF: none), for the birdie skip
	uint8_t since_priority;	// stops since the start channel
	// W2WFP scan lists (docs/spec/w2wfp.md 18). A scan list's entries take the place of zone positions: the sweep, the
	// origin and the nuisance bitmap are its indices, and the radio core maps an index to a channel number. Only what a
	// scan needs is kept: the list's number, how many entries it has, and its priority channels' numbers
	uint16_t pri[2];	// the priority channels' numbers (0: none)
	uint16_t origin_ch;	// the channel the scan started on (a "Selected" priority, the revert channel)
	uint16_t last_ch;	// the last channel the scan stopped on a call (Last called, Last used)
	uint16_t back_ch;	// the stop a look-back check goes back to
	uint16_t back_pos;	// ... and its index in the set the scan visits (a zone position or a list entry)
	uint32_t lookback_ms;	// how often the priority channels are checked, and
	uint32_t lookback2_ms;	// ... how often while the scan holds a signal (0: never while holding)
	uint32_t lookback_at;	// when the last check started
	uint8_t list;		// the scan list in use (0: the zone's own channels)
	uint8_t list_n;		// its entries
	uint8_t name_len;	// its name's stored length (its channels start after it)
	uint8_t revert;		// scan_revert_t
	uint8_t pri_at;		// 0: pri[0] is checked next
	uint8_t pri_check;	// this stop is a look-back check on a priority channel
	uint8_t pri_ch;		// the priority channel the check is on (0: none)
	// Nuisance delete: zone positions, or VFO frequencies, left out until the scan stops
	uint8_t skip[(CODEPLUG_ZONE_MAX + 7) / 8];
	uint32_t skip_hz[SCAN_VFO_NUISANCE_MAX];
	uint8_t skipped;
	// VFO range (inclusive)
	uint32_t lo_hz, hi_hz;
	// The signal strength floor (scan_level): each stop's lowest reading past the settle, for the last stops
	int16_t stop_min_dbm;
	bool stop_min_ok;
	int16_t floor_dbm[SCAN_FLOOR_STOPS];
	uint8_t floor_n, floor_at;
	// Statistics for the debug link
	uint32_t steps;
	uint32_t holds;
	uint32_t probes;	// stops probed
	uint32_t stats_synced;	// stops with sync heard
} scan_t;

// Whether a zone position can be scanned (readable, not scan_skip); supplied by the radio core
typedef bool (*scan_usable_fn)(uint16_t pos, void *ctx);

void scan_begin(scan_t *s, uint8_t kind, const scan_cfg_t *cfg, uint32_t now_ms);
void scan_end(scan_t *s);
static inline bool scan_on(const scan_t *s) { return s->kind != SCAN_OFF; }

// The radio core tuned a new stop
void scan_tuned(scan_t *s, uint32_t now_ms);
// Every poll while scanning (not while paused). active: a signal worth stopping for (FM: the squelch is open with
// the right tone; DMR: a call that passes the filters is playing). carrier: something on the frequency. sync: a
// signal of the channel's own kind (DMR: bursts with its color code; it counts as a carrier too)
scan_act_t scan_poll(scan_t *s, uint32_t now_ms, bool active, bool carrier, bool sync);
// A signal strength reading on this stop (every poll): past the settle, it counts toward the floor
void scan_level(scan_t *s, uint32_t now_ms, int16_t dbm);
// The lowest reading of the last SCAN_FLOOR_STOPS stops before this one (what the receiver reads on an empty
// channel, give or take a signal on every one of them). False before a stop has been read
bool scan_floor(const scan_t *s, int16_t *dbm);
// Monitor held, or anything else that stops the stepping for a while; resume restarts the current stop's listen
void scan_pause(scan_t *s, bool paused, uint32_t now_ms);
// Our own transmission on this stop (dual watch keeps going through PTT): every poll while it lasts. After it, the
// stop waits as after a signal (RESUME: the delay, or a reply holds it)
void scan_talked(scan_t *s, uint32_t now_ms);

// The next zone position of count, skipping nuisance-deleted and unusable ones, with priority revisits (SCAN_ZONE).
// -1 when nothing can be scanned
int scan_next_pos(scan_t *s, uint16_t count, scan_usable_fn usable, void *ctx);

// --- W2WFP scan lists (docs/spec/w2wfp.md 18) ---
// The list this scan follows, as the radio core read it from the codeplug when the scan started: its number, entries,
// the priority channels' numbers, the revert channel, the two look-back intervals and the channel the scan started on.
// Look-back A 0 with a priority channel named becomes SCAN_LOOKBACK_MS. Call after scan_begin (which clears the rest)
void scan_list_set(scan_t *s, uint8_t list, uint8_t n, const uint16_t pri[2], uint8_t revert, uint32_t lookback_ms,
		   uint32_t lookback2_ms, uint16_t origin_ch);
// The priority channel a look-back check takes now, 0 when none is due: no list with a priority, a check already
// running, the interval not passed, or the receiver already on that channel. The interval is Look-back A while the
// scan searches and Look-back B while it holds a signal (0: never while holding). The radio core tunes it as a stop
uint16_t scan_priority_due(scan_t *s, uint16_t stop_ch, uint32_t now_ms);
// The check is tuned: the scan runs its usual stop there, and scan_priority_end takes it back afterwards
void scan_priority_mark(scan_t *s, uint16_t ch, uint16_t back_ch, uint16_t back_pos, uint32_t now_ms);
// The check found nothing: the channel to go back to, 0 when this stop is no check. The sweep is where it was
uint16_t scan_priority_end(scan_t *s);
static inline bool scan_priority_stop(const scan_t *s) { return s->pri_check != 0; }
// The channel PTT talks on during the scan (scan_revert_t), 0 for a scan without a list: the radio core's own rule
// then (talk back on a signal, else the channel the scan started on)
uint16_t scan_revert_channel(const scan_t *s, uint16_t stop_ch, bool on_call);
// A call heard on this stop: the channel Last called and Last used name
void scan_called(scan_t *s, uint16_t ch);
// The next VFO frequency after hz by step inside [lo_hz, hi_hz], wrapping, skipping nuisance frequencies. 0 if none
uint32_t scan_next_hz(const scan_t *s, uint32_t hz, uint32_t step);

// Leave this stop out until the scan ends. False if it was already left out or the list is full
bool scan_nuisance_pos(scan_t *s, uint16_t pos);
// W2WFP (w2wfp.md 18.3): a stop the radio can't tune (a list's entry no zone holds) left out until the scan ends, not
// counted as a nuisance skip. False if it was already left out
bool scan_drop_pos(scan_t *s, uint16_t pos);
bool scan_nuisance_hz(scan_t *s, uint32_t hz);
bool scan_pos_skipped(const scan_t *s, uint16_t pos);

// --- Open25 quality of use (kept in scan.c's own RAM, not in scan_t: the radio core's RAM is the tight one) ---
//
// Birdie skip: a stop whose probe runs out while a carrier is still there and nothing of the channel's kind (no sync,
// no tone match, no call) was heard, SCAN_BIRDIE_PROBES sweeps in a row, is left out for SCAN_BIRDIE_SKIP_MS: a stuck
// carrier, a birdie or interference stops costing the probe time on every sweep. A call heard there clears its count.
// When every stop is left out the skips are ignored, so a birdie never ends a scan
#define SCAN_BIRDIE_PROBES	3
#define SCAN_BIRDIE_SKIP_MS	300000u
// Is position pos (a zone position or a list entry) left out as a birdie now
bool scan_birdie_skipped(uint16_t pos, uint32_t now_ms);
// Stops left out as birdies now, and in all since power on
uint8_t scan_birdies_now(uint32_t now_ms);
uint32_t scan_birdie_total(void);

// Activity log: the channels the scan stopped on for a call, plus the DMR calls it passed over (another talk group,
// a private call, one privacy keeps muted), how many times, for how long in all and when last, for the debug link
// (and the console's scan activity list). Kept across scans until power off; the least recently heard entry gives
// way when it is full
#define SCAN_ACT_MAX		16
typedef struct {
	uint16_t ch;		// codeplug channel number (0: VFO)
	uint16_t hits;
	uint32_t last_ms;	// when the last call began here
	uint32_t total_ms;	// time held on calls here
	char name[CODEPLUG_NAME_LEN + 1];
} scan_act_t_entry;
// A call began on channel ch (the radio core calls this as the scan stops on it)
void scan_activity_hit(uint16_t ch, const char *name, uint32_t now_ms);
// The log (n entries), most recently heard first
const scan_act_t_entry *scan_activity(uint8_t *n);
void scan_activity_clear(void);

#endif
