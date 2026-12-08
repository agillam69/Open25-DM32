// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// The scan engine (scan.h)
#include <string.h>
#include "radio/scan.h"
#include "config.h"

#if CONFIG_SCAN

// ---- Open25 quality of use (scan.h): the birdie skip and the activity log, in this file's RAM ----
#define POS_NONE	0xFFFFu
static uint8_t birdie_n[CODEPLUG_ZONE_MAX];	// probes in a row that ran out on a bare carrier
static uint32_t birdie_until[CODEPLUG_ZONE_MAX];	// left out until (0: not)
static uint32_t birdie_total;
static uint32_t now_seen;			// the clock as the engine last saw it (scan_next_pos has none)
static scan_act_t_entry act[SCAN_ACT_MAX];
static uint8_t act_n;
static bool act_open;				// act[0] is the call held on this stop

static bool until_ok(uint32_t until, uint32_t now_ms)
{
	return until != 0 && (int32_t)(until - now_ms) > 0;
}

bool scan_birdie_skipped(uint16_t pos, uint32_t now_ms)
{
	return pos < CODEPLUG_ZONE_MAX && until_ok(birdie_until[pos], now_ms);
}

uint8_t scan_birdies_now(uint32_t now_ms)
{
	uint8_t n = 0;
	for (uint16_t i = 0; i < CODEPLUG_ZONE_MAX; i++) {
		n = (uint8_t)(n + (until_ok(birdie_until[i], now_ms) ? 1u : 0u));
	}
	return n;
}

uint32_t scan_birdie_total(void)
{
	return birdie_total;
}

// The probe on the current stop ran out: on a bare carrier (no sync, nothing to stop for) it counts toward a skip
static void birdie_probe_out(const scan_t *s, bool bare, uint32_t now_ms)
{
	uint16_t cur_pos = s->cur_pos;
	if (!s->cfg.birdie || s->kind != SCAN_ZONE || s->pri_check != 0 || cur_pos >= CODEPLUG_ZONE_MAX) {
		return;
	}
	if (!bare) {
		birdie_n[cur_pos] = 0;
		return;
	}
	if (++birdie_n[cur_pos] >= SCAN_BIRDIE_PROBES) {
		birdie_n[cur_pos] = 0;
		birdie_until[cur_pos] = (now_ms + SCAN_BIRDIE_SKIP_MS) | 1u;
		birdie_total++;
	}
}

void scan_activity_hit(uint16_t ch, const char *name, uint32_t now_ms)
{
	uint8_t k = 0;
	while (k < act_n && act[k].ch != ch) {
		k++;
	}
	scan_act_t_entry e;
	if (k < act_n) {
		e = act[k];
	} else {
		memset(&e, 0, sizeof(e));
		e.ch = ch;
		k = act_n < SCAN_ACT_MAX ? act_n++ : (uint8_t)(SCAN_ACT_MAX - 1u);	// full: the least recent gives way
	}
	if (name != NULL) {
		strncpy(e.name, name, CODEPLUG_NAME_LEN);
		e.name[CODEPLUG_NAME_LEN] = '\0';
	}
	if (e.hits != 0xFFFFu) {
		e.hits++;
	}
	e.last_ms = now_ms != 0 ? now_ms : 1u;
	memmove(&act[1], &act[0], k * sizeof(act[0]));	// most recent first
	act[0] = e;
	act_open = true;
}

const scan_act_t_entry *scan_activity(uint8_t *n)
{
	*n = act_n;
	return act;
}

void scan_activity_clear(void)
{
	act_n = 0;
	act_open = false;
	memset(act, 0, sizeof(act));
}

static void phase(scan_t *s, uint8_t p, uint32_t now_ms)
{
	s->phase = p;
	s->phase_ms = now_ms;
}

void scan_begin(scan_t *s, uint8_t kind, const scan_cfg_t *cfg, uint32_t now_ms)
{
	uint16_t origin_pos = s->origin_pos;
	uint32_t origin_hz = s->origin_hz, lo = s->lo_hz, hi = s->hi_hz;
	bool origin_vfo = s->origin_vfo;
	memset(s, 0, sizeof(*s));
	// The caller sets the origin and the VFO range before scan_begin
	s->origin_pos = origin_pos;
	s->origin_hz = origin_hz;
	s->origin_vfo = origin_vfo;
	s->lo_hz = lo;
	s->hi_hz = hi;
	s->sweep_pos = origin_pos;
	s->kind = kind;
	s->cfg = *cfg;
	s->tuned_ms = now_ms;
	phase(s, SCAN_PH_LISTEN, now_ms);
	// Open25: a new scan starts with no birdie left out (its stops may be another zone's)
	memset(birdie_n, 0, sizeof(birdie_n));
	memset(birdie_until, 0, sizeof(birdie_until));
	s->cur_pos = origin_pos;	// the scan starts on its origin
	act_open = false;
	now_seen = now_ms;
}

void scan_end(scan_t *s)
{
	s->kind = SCAN_OFF;
	s->phase = SCAN_PH_LISTEN;
	s->skipped = 0;
	memset(s->skip, 0, sizeof(s->skip));
	memset(s->skip_hz, 0, sizeof(s->skip_hz));
}

void scan_tuned(scan_t *s, uint32_t now_ms)
{
	if (s->stop_min_ok) {
		s->floor_dbm[s->floor_at] = s->stop_min_dbm;
		s->floor_at = (uint8_t)((s->floor_at + 1u) % SCAN_FLOOR_STOPS);
		if (s->floor_n < SCAN_FLOOR_STOPS) {
			s->floor_n++;
		}
		s->stop_min_ok = false;
	}
	s->tuned_ms = now_ms;
	s->heard = false;
	s->synced = false;
	s->steps++;
	phase(s, SCAN_PH_LISTEN, now_ms);
	act_open = false;
	now_seen = now_ms;
}

void scan_level(scan_t *s, uint32_t now_ms, int16_t dbm)
{
	if (now_ms - s->tuned_ms < SCAN_SETTLE_MS) {
		return;
	}
	if (!s->stop_min_ok || dbm < s->stop_min_dbm) {
		s->stop_min_dbm = dbm;
		s->stop_min_ok = true;
	}
}

bool scan_floor(const scan_t *s, int16_t *dbm)
{
	if (s->floor_n == 0) {
		return false;
	}
	int16_t m = s->floor_dbm[0];
	for (uint8_t i = 1; i < s->floor_n; i++) {
		if (s->floor_dbm[i] < m) {
			m = s->floor_dbm[i];
		}
	}
	*dbm = m;
	return true;
}

void scan_pause(scan_t *s, bool paused, uint32_t now_ms)
{
	if (paused && s->phase != SCAN_PH_PAUSED) {
		phase(s, SCAN_PH_PAUSED, now_ms);
	} else if (!paused && s->phase == SCAN_PH_PAUSED) {
		s->tuned_ms = now_ms;
		s->heard = false;
		s->synced = false;
		phase(s, SCAN_PH_LISTEN, now_ms);
	}
}

void scan_talked(scan_t *s, uint32_t now_ms)
{
	s->tuned_ms = now_ms;	// the settle again: the receiver comes back from transmitting
	s->heard = false;
	s->synced = false;
	phase(s, SCAN_PH_RESUME, now_ms);
}

static scan_act_t hold(scan_t *s, uint32_t now_ms)
{
	if (s->cur_pos < CODEPLUG_ZONE_MAX && s->pri_check == 0) {
		birdie_n[s->cur_pos] = 0;		// Open25: a call here: not a birdie
	}
	s->holds++;
	phase(s, SCAN_PH_HOLD, now_ms);
	return s->cfg.resume == SCAN_RESUME_STOP ? SCAN_ACT_STOP : SCAN_ACT_NONE;
}

scan_act_t scan_poll(scan_t *s, uint32_t now_ms, bool active, bool carrier, bool sync)
{
	if (s->kind == SCAN_OFF || s->phase == SCAN_PH_PAUSED) {
		return SCAN_ACT_NONE;
	}
	uint32_t since_tune = now_ms - s->tuned_ms;
	uint32_t in_phase = now_ms - s->phase_ms;
	now_seen = now_ms;
	if (since_tune < SCAN_SETTLE_MS) {
		return SCAN_ACT_NONE;
	}
	if (carrier || sync) {
		s->heard_ms = now_ms;
		s->heard = true;
	}
	if (sync && !s->synced) {
		s->synced = true;
		s->stats_synced++;
	}
	// A carrier now, or (carrier_hold_ms) a moment ago: a TDMA signal is off the air half the time
	bool heard = s->heard && now_ms - s->heard_ms <= s->cfg.carrier_hold_ms;
	switch (s->phase) {
	case SCAN_PH_LISTEN:
		if (active) {
			return hold(s, now_ms);
		}
		// A look-back check is a short listen for a carrier, not a stop: nothing there and the scan goes back at once,
		// with no probe to wait for a tone or a call on a channel that is quiet (w2wfp.md 18.4). A carrier it does
		// hear takes the usual path, probe included
		if (since_tune >= (s->pri_check ? SCAN_PRI_LISTEN_MS : s->cfg.dwell_ms)) {
			if (heard && s->cfg.probe_ms != 0) {
				s->probes++;
				phase(s, SCAN_PH_PROBE, now_ms);
				return SCAN_ACT_NONE;
			}
			return SCAN_ACT_NEXT;
		}
		return SCAN_ACT_NONE;
	case SCAN_PH_PROBE: {
		if (active) {
			return hold(s, now_ms);
		}
		// Sync: a call of the channel's kind is on, give its late entry the time it needs
		uint32_t limit = s->synced && s->cfg.sync_ms > s->cfg.probe_ms ? s->cfg.sync_ms : s->cfg.probe_ms;
		if (heard && in_phase >= limit) {
			birdie_probe_out(s, !s->synced, now_ms);	// Open25: ran out with the carrier still there
			return SCAN_ACT_NEXT;
		}
		return !heard ? SCAN_ACT_NEXT : SCAN_ACT_NONE;
	}
	case SCAN_PH_HOLD:
		if (!active) {
			if (act_open && act_n != 0) {
				act[0].total_ms += in_phase;	// Open25: the activity log's time on calls
			}
			phase(s, SCAN_PH_RESUME, now_ms);
			return SCAN_ACT_NONE;
		}
		if (s->cfg.resume == SCAN_RESUME_TIME && s->cfg.hold_ms != 0 && in_phase >= s->cfg.hold_ms) {
			return SCAN_ACT_NEXT;
		}
		return SCAN_ACT_NONE;
	case SCAN_PH_RESUME:
		if (active) {
			phase(s, SCAN_PH_HOLD, now_ms);	// the same signal again (a pause between overs)
			return SCAN_ACT_NONE;
		}
		return in_phase >= s->cfg.delay_ms ? SCAN_ACT_NEXT : SCAN_ACT_NONE;
	default:
		return SCAN_ACT_NONE;
	}
}

bool scan_pos_skipped(const scan_t *s, uint16_t pos)
{
	return pos < CODEPLUG_ZONE_MAX && (s->skip[pos / 8] & (1u << (pos % 8))) != 0;
}

bool scan_nuisance_pos(scan_t *s, uint16_t pos)
{
	if (pos >= CODEPLUG_ZONE_MAX || scan_pos_skipped(s, pos)) {
		return false;
	}
	s->skip[pos / 8] |= (uint8_t)(1u << (pos % 8));
	s->skipped++;
	return true;
}

bool scan_drop_pos(scan_t *s, uint16_t pos)
{
	if (pos >= CODEPLUG_ZONE_MAX || scan_pos_skipped(s, pos)) {
		return false;
	}
	s->skip[pos / 8] |= (uint8_t)(1u << (pos % 8));
	return true;
}

bool scan_nuisance_hz(scan_t *s, uint32_t hz)
{
	for (uint8_t i = 0; i < SCAN_VFO_NUISANCE_MAX; i++) {
		if (s->skip_hz[i] == hz) {
			return false;
		}
		if (s->skip_hz[i] == 0) {
			s->skip_hz[i] = hz;
			s->skipped++;
			return true;
		}
	}
	return false;
}

static bool birdies_honoured = true;	// Open25: false for the second pass, when birdies left nothing else

static bool pos_ok(const scan_t *s, uint16_t pos, scan_usable_fn usable, void *ctx)
{
	return !scan_pos_skipped(s, pos) && !(birdies_honoured && scan_birdie_skipped(pos, now_seen)) && usable(pos, ctx);
}

static int next_pos(scan_t *s, uint16_t count, scan_usable_fn usable, void *ctx);

int scan_next_pos(scan_t *s, uint16_t count, scan_usable_fn usable, void *ctx)
{
	birdies_honoured = true;
	int p = next_pos(s, count, usable, ctx);
	if (p < 0) {
		birdies_honoured = false;	// only birdies left: they are scanned after all
		p = next_pos(s, count, usable, ctx);
		birdies_honoured = true;
	}
	s->cur_pos = p >= 0 ? (uint16_t)p : POS_NONE;
	return p;
}

static int next_pos(scan_t *s, uint16_t count, scan_usable_fn usable, void *ctx)
{
	if (count == 0) {
		return -1;
	}
	bool origin_ok = s->origin_pos < count && pos_ok(s, s->origin_pos, usable, ctx);
	if (s->cfg.priority && origin_ok && s->since_priority >= SCAN_PRIORITY_EVERY) {
		s->since_priority = 0;
		return s->origin_pos;
	}
	for (uint16_t i = 1; i <= count; i++) {
		uint16_t p = (uint16_t)((s->sweep_pos + i) % count);
		if (s->cfg.priority && p == s->origin_pos && count > 1) {
			continue;	// visited by the priority revisits
		}
		if (pos_ok(s, p, usable, ctx)) {
			s->sweep_pos = p;
			if (s->cfg.priority) {
				s->since_priority++;
			}
			return p;
		}
	}
	if (origin_ok) {
		s->since_priority = 0;
		return s->origin_pos;	// priority on and the start channel is the only one left
	}
	return -1;
}

// --- W2WFP scan lists (docs/spec/w2wfp.md 18) ---

void scan_list_set(scan_t *s, uint8_t list, uint8_t n, const uint16_t pri[2], uint8_t revert, uint32_t lookback_ms,
		   uint32_t lookback2_ms, uint16_t origin_ch)
{
	s->list = list;
	s->list_n = n;
	s->pri[0] = pri[0];
	s->pri[1] = pri[1];
	s->revert = revert;
	s->lookback_ms = lookback_ms;
	s->lookback2_ms = lookback2_ms;
	// A codeplug that names a priority channel means it to be looked at: with no look-back of its own the list gets the
	// usual one, as a Kenwood's does. A list with no priority channel has nothing to check at any interval
	if ((pri[0] != 0 || pri[1] != 0) && s->lookback_ms == 0) {
		s->lookback_ms = SCAN_LOOKBACK_MS;
	}
	s->origin_ch = origin_ch;
	s->lookback_at = s->tuned_ms;
}

uint16_t scan_priority_due(scan_t *s, uint16_t stop_ch, uint32_t now_ms)
{
	// While a signal is held the check waits for Look-back B (0: never while holding): a call being listened to is not
	// left every interval of the searching scan (w2wfp.md 18.4)
	uint32_t every = s->phase == SCAN_PH_HOLD ? s->lookback2_ms : s->lookback_ms;
	if (s->kind != SCAN_ZONE || s->list == 0 || every == 0 || s->pri_check != 0) {
		return 0;
	}
	// A paused scan (the monitor) is not moved off its stop, and neither is a check already running
	if (s->phase == SCAN_PH_PAUSED || now_ms - s->lookback_at < every) {
		return 0;
	}
	for (uint8_t i = 0; i < 2; i++) {
		uint16_t ch = s->pri[(s->pri_at + i) % 2];
		if (ch != 0 && ch != stop_ch) {
			return ch;
		}
	}
	return 0;
}

void scan_priority_mark(scan_t *s, uint16_t ch, uint16_t back_ch, uint16_t back_pos, uint32_t now_ms)
{
	s->pri_check = 1;
	s->pri_ch = ch;
	s->back_ch = back_ch;
	s->back_pos = back_pos;
	s->lookback_at = now_ms;
	// The other priority channel is checked next, so two of them are looked at in turn
	if (s->pri[0] == ch) {
		s->pri_at = 1;
	} else if (s->pri[1] == ch) {
		s->pri_at = 0;
	}
}

uint16_t scan_priority_end(scan_t *s)
{
	if (s->pri_check == 0) {
		return 0;
	}
	uint16_t back = s->back_ch;
	s->pri_check = 0;
	s->pri_ch = 0;
	s->back_ch = 0;
	return back;
}

uint16_t scan_revert_channel(const scan_t *s, uint16_t stop_ch, bool on_call)
{
	if (s->kind != SCAN_ZONE || s->list == 0) {
		return 0;
	}
	uint16_t sel = s->origin_ch != 0 ? s->origin_ch : stop_ch;
	switch (s->revert) {
	case SCAN_REVERT_LAST_CALLED:
	case SCAN_REVERT_LAST_USED:
		return s->last_ch != 0 ? s->last_ch : sel;
	case SCAN_REVERT_PRIORITY:
		return s->pri[0] != 0 ? s->pri[0] : sel;
	case SCAN_REVERT_SELECTED_TALKBACK:
		return on_call ? stop_ch : sel;
	case SCAN_REVERT_SELECTED:
	default:
		return sel;
	}
}

void scan_called(scan_t *s, uint16_t ch)
{
	s->last_ch = ch;
}

static bool hz_skipped(const scan_t *s, uint32_t hz, uint32_t step)
{
	for (uint8_t i = 0; i < SCAN_VFO_NUISANCE_MAX && s->skip_hz[i] != 0; i++) {
		uint32_t d = hz > s->skip_hz[i] ? hz - s->skip_hz[i] : s->skip_hz[i] - hz;
		if (d < step / 2 + 1) {
			return true;
		}
	}
	return false;
}

uint32_t scan_next_hz(const scan_t *s, uint32_t hz, uint32_t step)
{
	if (step == 0 || s->hi_hz < s->lo_hz) {
		return 0;
	}
	uint32_t n = (s->hi_hz - s->lo_hz) / step + 1;
	for (uint32_t i = 0; i < n; i++) {
		if (hz < s->lo_hz || hz > s->hi_hz || s->hi_hz - hz < step) {
			hz = s->lo_hz;
		} else {
			hz += step;
		}
		if (!hz_skipped(s, hz, step)) {
			return hz;
		}
	}
	return 0;
}

#endif
