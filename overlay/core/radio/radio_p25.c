// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// Copyright (c) 2026 Open25-DM32 Authors
// P25 conventional on a channel, the radio core's side (radio_p25.h)
#include "config.h"
#if CONFIG_P25	// the whole file
#include <stddef.h>
#include <string.h>
#include "board.h"
#include "radio/radio_p25.h"
#include "p25/p25_codeplug.h"
#include "codeplug/codeplug_modes.h"
#include "radio/radio_bands.h"
#if CONFIG_IMBE
#include "p25/p25Voice.h"
#endif
#if CONFIG_P25_TRUNK
#include "hal_time.h"
#include "p25/p25_follow.h"
#if CONFIG_P25_PHASE2
#include "dmr/ambe/ambeVoice.h"
#include "p25/p25p2_call.h"
#include "p25/p25p2_rx.h"
#if CONFIG_DEBUGLINK
#include "debuglink/p2_tap.h"
#endif
#endif

// A trunked channel's follower (docs/spec/p25-trunking.md 7) and what it runs on. The provider's task hands it units
// and calls, the radio task ticks it and carries out its retunes; the two never run it at once (enter_* below)
typedef struct {
	p25_follow_t f;
	p25_follow_cfg_t cfg;
	p25_follow_cc_t cc[P25_CP_CTL_MAX];
	p25_follow_iden_t iden[P25_FOLLOW_IDENS];
	// The talk groups followed besides the channel's own: its RX group list's (nbase: Open25's load, P25_CP_GROUPS_MAX
	// of them), then W2WFP's scan's (w2wfp.md 26, the zone's or scan list's talk group channels of this system) while
	// it runs. Open25's zone scan of a whole system swaps cfg.groups to its own set instead (scan_apply)
	uint16_t groups[RADIO_P25_TRUNK_GROUPS];
	uint8_t nbase;
	// The last retune the follower asked (its tune hook, from either task): want moves past done until the radio
	// task has carried it out
	volatile uint8_t want, done;
	uint8_t what;
	uint32_t hz, id;
	uint8_t slot;			// the voice channel's TDMA slot, P25_FOLLOW_SLOT_NONE for an FDMA one
	bool owed;			// the receiver is on the new frequency, the follower not told yet
	volatile uint8_t in_prov, in_radio;	// which task is inside the follower
	// The inbound burst the follower asked last (its send hook, from either task), as want / done above
	volatile uint8_t burst_want, burst_done;
	uint32_t burst_hz;
	uint8_t burst[P25_TSBK_BYTES];
	// PTT and the end of our transmission, for the follower at the radio task's next turn inside it
	bool ptt, talk_end;
	uint8_t ptt_seq, ptt_done;
	bool nogo_kept;			// this system's control channels are in nogo_hz
	bool mot_auto;			// Open25: the system's Motorola option: the switch goes on after a while held
	uint32_t t_cc;			// ... a control channel held since (0 not yet)
	volatile int16_t level_dbm;	// Open25 (dev32): the receiver's level, from the radio task (radio_p25_level)
	int8_t roam_dbm;		// ... the system's roam level, 0: the radio's
} p25_trunk_t;
_Static_assert(P25_CP_IDEN_MAX == P25_FOLLOW_IDENS, "one identifier plan size");
_Static_assert(RADIO_P25_TRUNK_HUNT == P25_FOLLOW_HUNT && RADIO_P25_TRUNK_CONTROL == P25_FOLLOW_CONTROL &&
	       RADIO_P25_TRUNK_VOICE == P25_FOLLOW_VOICE, "the view's trunking states are the follower's");
#endif

// What runs while P25 is on: the engine and, with the decoder, the voice path's queue and decoder memory. On a
// trunked channel the follower too, and its set-up as the codeplug gives it, read before the voice path starts
typedef struct {
	p25_engine_t eng;
#if CONFIG_P25_TRUNK
	p25_trunk_t trunk;
	union {
#if CONFIG_IMBE
		p25_voice_mem_t voice;
#endif
		p25_trunk_cfg_t load;
	};
#elif CONFIG_IMBE
	p25_voice_mem_t voice;
#endif
} p25_mem_t;

#if defined(HAL_VOCODER_LEND_BYTES) && !CONFIG_P25_PHASE2
#define P25_MEM_LENT	1
#else
#define P25_MEM_LENT	0
#endif
#if P25_MEM_LENT
// The platform's DMR vocoder lends its memory while P25 runs (hal_vocoder_t.lend): no copy here. With Phase 2 the
// vocoder plays a TDMA call while the follower runs, so P25 has its own (docs/p25-phase2.md 3)
_Static_assert(sizeof(p25_mem_t) <= HAL_VOCODER_LEND_BYTES, "P25 does not fit the memory the vocoder lends");
#else
static p25_mem_t own_mem;
#endif

#if CONFIG_IMBE
#define SILENCE		imbe_silence
#else
// No decoder in the build: the silence frame (pitch code 216) for what the engine sends
static const uint8_t silence_frame[P25_IMBE_BYTES] = { 0xD8 };
#define SILENCE		silence_frame
#endif

static const radio_p25_settings_t defaults = {
	.rx_nac = P25_NAC_DEFAULT, .tx_nac = P25_NAC_DEFAULT, .rx_tgid = 0, .talkaround = RADIO_P25_TA_AUTO,
	.unit_call = false, .tx_dst = 1, .unit_id = 0,
};
static radio_p25_settings_t set;
static p25_mem_t *mem;			// while running
static radio_p25_stats_t stats;
static p25_call_stats_t call_base;	// the call layer's counters when the engine started (they restart with it)
static air_session_stats_t air_base;
static uint32_t rx_calls_base, tx_calls_base, filler_base;
#if CONFIG_P25_TRUNK
static bool trunk;			// the engine runs a trunked channel
// Open25 (dev25): what the last visits learned (p25_follow_memory), so a zone scan's next stop finds the control
// channel at once instead of hunting the list again. Open25 (dev27): kept per trunked system, not per channel (found on
// air with dev26: six channels of one system each hunted from the top, as none had locked on itself within a stop; the
// control channel list and its indexes are the system's, so any channel's visit serves them all)
#define TRUNK_MEMS	8
static struct {
	uint16_t number;	// the system's number + 1 (0: free)
	p25_follow_mem_t m;
} trunk_mem[TRUNK_MEMS];
static uint8_t trunk_mem_next;
static uint16_t trunk_no;		// the trunked system running (its number + 1)
static p25_follow_mem_t trunk_seed;	// cfg.mem of the follower running (kept until it ends)
// Open25 (dev25): talk groups locked out and the one held, for every trunked channel (RAM: until the radio is off;
// the console sends its list again when it connects). Written by the UI and debug link tasks, read by the follower:
// one 16-bit store each
static volatile uint16_t tg_lockout[RADIO_P25_LOCKOUTS];
static volatile uint16_t tg_hold;

static p25_follow_mem_t *trunk_mem_find(uint16_t number)
{
	for (uint8_t k = 0; number && k < TRUNK_MEMS; k++)
		if (trunk_mem[k].number == number)
			return &trunk_mem[k].m;
	return NULL;
}

static void trunk_mem_keep(uint16_t number, const p25_follow_mem_t *m)
{
	p25_follow_mem_t *slot = trunk_mem_find(number);

	if (!number)
		return;
	if (slot == NULL) {
		trunk_mem[trunk_mem_next].number = number;
		slot = &trunk_mem[trunk_mem_next].m;
		trunk_mem_next = (uint8_t)((trunk_mem_next + 1u) % TRUNK_MEMS);
	}
	*slot = *m;
}
static radio_p25_trunk_view_t tview;	// the radio task's copy, for any task
static uint8_t twhy;			// RADIO_TRUNK_WHY_* of the last PTT refused or request failed
static bool ttx;			// the follower's transmit side is on
#endif

// Frequencies of systems heard naming a blocked WACN or system ID since power on (RAM only, cleared by
// radio_p25_init): a trunked channel with any of them as a control channel starts with its transmit side blocked
// (P25_FOLLOW_BLOCKED), a conventional channel on one refuses PTT. With the table full, every P25 channel does
#define NOGO_MAX	8u
static uint32_t nogo_hz[NOGO_MAX];
static uint8_t nogo_n;
static bool nogo_full;

static bool nogo_has(uint32_t hz)
{
	for (uint8_t i = 0; i < nogo_n; i++)
		if (nogo_hz[i] == hz)
			return true;
	return false;
}

static void nogo_add(uint32_t hz)
{
	if (hz == 0 || nogo_has(hz))
		return;
	if (nogo_n == NOGO_MAX) {
		nogo_full = true;
		return;
	}
	nogo_hz[nogo_n++] = hz;
}

static uint32_t conv_tx_hz;
static uint32_t conv_hz;		// a conventional channel's frequency

// The call layer heard link control naming a blocked system on this conventional channel: its frequency in the table
static void conv_keep(void)
{
	if (mem->eng.rx.stats.sys_no_tx != 0) {
		nogo_add(conv_hz);
		nogo_add(conv_tx_hz);
	}
}

static bool p25_no_tx(void)
{
	if (mem == NULL || radio_p25_trunked())
		return false;
	conv_keep();
	return nogo_full || nogo_has(conv_hz) || nogo_has(conv_tx_hz);
}

#if CONFIG_P25_TRUNK
// The follower blocked this system: its programmed control channels and the one held, for the rest of this power on
static void nogo_keep(p25_trunk_t *t)
{
	for (uint8_t i = 0; i < t->cfg.ncc; i++)
		nogo_add(t->cc[i].hz);
	nogo_add(tview.v.cc_hz);
	t->nogo_kept = true;
}
#endif

void radio_p25_init(const hal_audio_t *audio)
{
	set = defaults;
	mem = NULL;
	nogo_n = 0;
	nogo_full = false;
#if CONFIG_IMBE
	p25VoiceInit(audio);
#else
	(void)audio;
#endif
}

void radio_p25_settings(radio_p25_settings_t *out)
{
	*out = set;
}

void radio_p25_set_settings(const radio_p25_settings_t *s)
{
	set = *s;
	set.rx_nac &= 0xFFFu;
	set.tx_nac &= 0xFFFu;
	set.unit_id &= 0xFFFFFFu;
	set.tx_dst &= set.unit_call ? 0xFFFFFFu : 0xFFFFu;
	if (set.talkaround > RADIO_P25_TA_OFF)
		set.talkaround = RADIO_P25_TA_AUTO;
}

// What PTT calls: talk group or unit dst
static void talk_lc(p25_lc_t *lc, bool unit, uint32_t dst)
{
	lc->lcf = unit ? P25_LCF_UNIT : P25_LCF_GROUP;
	if (unit)
		lc->dst = dst & 0xFFFFFFu;
	else
		lc->tgid = (uint16_t)dst;
}

void radio_p25_params(const channel_t *ch, uint16_t number, uint32_t own_id, p25_engine_cfg_t *cfg)
{
	p25_conv_cfg_t cc;

	memset(cfg, 0, sizeof(*cfg));
	cfg->silence = SILENCE;
	if (number != 0 && p25_conv_load(number, ch, &cc)) {
		// A stored P25 channel (docs/spec/p25-codeplug.md 2). Selective: its talk group, everyone and unit calls to
		// us; a channel that calls a unit or everyone keeps only the last two
		cfg->rx_nac = cc.conv.rx_nac;
		cfg->tx_nac = cc.conv.tx_nac;
		if (cc.conv.squelch == P25_SQUELCH_SELECTIVE)
			cfg->rx_tgid = cc.target_unit ? (uint16_t)P25_TGID_EVERYONE : (uint16_t)cc.target;
		cfg->unit_id = (set.unit_id != 0 ? set.unit_id : cc.unit_id) & 0xFFFFFFu;
		talk_lc(&cfg->tx_lc, cc.target_unit, cc.target);
		cfg->talkaround = cc.talkaround;
		return;
	}
	cfg->rx_nac = set.rx_nac;
	cfg->tx_nac = set.tx_nac;
	cfg->rx_tgid = set.rx_tgid;
	cfg->unit_id = (set.unit_id != 0 ? set.unit_id : p25_radio_unit_id(own_id)) & 0xFFFFFFu;
	talk_lc(&cfg->tx_lc, set.unit_call, set.tx_dst);
	cfg->talkaround = set.talkaround == RADIO_P25_TA_ON ||
			  (set.talkaround == RADIO_P25_TA_AUTO && (ch->tx_hz == ch->rx_hz || ch->tx_hz == 0));
}

// The engine's configuration as settings: what the screen, the view and the debug link show
static void cfg_settings(const p25_engine_cfg_t *c, radio_p25_settings_t *out)
{
	out->rx_nac = c->rx_nac;
	out->tx_nac = c->tx_nac;
	out->rx_tgid = c->rx_tgid;
	out->talkaround = c->talkaround ? RADIO_P25_TA_ON : RADIO_P25_TA_OFF;
	out->unit_call = c->tx_lc.lcf == P25_LCF_UNIT;
	out->tx_dst = out->unit_call ? c->tx_lc.dst : c->tx_lc.tgid;
	out->unit_id = c->unit_id;
}

bool radio_p25_in_force(radio_p25_settings_t *out)
{
	p25_mem_t *m = mem;

	if (m == NULL)
		return false;
	cfg_settings(&m->eng.cfg, out);
	return true;
}

bool radio_p25_fits(void)
{
	return board.air != NULL && (p25_engine_fit(board.air) & AIR_FIT_RX) != 0;
}

bool radio_p25_take(channel_t *ch)
{
	bool kind = ch->kind == CODEPLUG_KIND_P25;
#if CONFIG_P25_TRUNK
	kind = kind || ch->kind == CODEPLUG_KIND_P25_TRUNK;
#endif
	if (!kind || !radio_p25_fits() || radio_listen_band(ch->rx_hz))
		return false;
	ch->mode = RADIO_MODE_P25;
	ch->bw = RADIO_BW_12K5;
	return true;
}

static p25_mem_t *mem_get(void)
{
#if P25_MEM_LENT
	size_t len = 0;
	void *m = board.vocoder != NULL && board.vocoder->lend != NULL ? board.vocoder->lend(&len) : NULL;
	if (m == NULL || len < sizeof(p25_mem_t) || ((uintptr_t)m & 7u) != 0) {
		return NULL;
	}
	stats.mem_lent++;
	return m;
#else
	return &own_mem;
#endif
}

#if CONFIG_P25_TRUNK
// One task at a time inside the follower, without a lock: each says it is in, then looks for the other. The task that
// finds the other in leaves again: the provider's drops that unit (the follower takes the next), the radio task's tick
// waits for its next. On one core, whichever runs second sees the other's flag
static bool enter(volatile uint8_t *mine, const volatile uint8_t *other)
{
	*mine = 1;
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	if (*other) {
		*mine = 0;
		return false;
	}
	return true;
}

static void leave(volatile uint8_t *mine)
{
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	*mine = 0;
}

// Engine hooks (provider's task): every unit and every call's fields to the follower
static void trunk_unit(const p25_rx_unit_t *u, void *ctx)
{
	p25_mem_t *m = mem;

	(void)ctx;
	if (m == NULL || !enter(&m->trunk.in_prov, &m->trunk.in_radio)) {
		stats.trunk_skips++;
		return;
	}
	p25_follow_unit(&m->trunk.f, u, hal_millis());
	leave(&m->trunk.in_prov);
}

static void trunk_call(const p25_call_t *c, void *ctx)
{
	p25_mem_t *m = mem;

	(void)ctx;
	if (m == NULL || !enter(&m->trunk.in_prov, &m->trunk.in_radio)) {
		stats.trunk_skips++;
		return;
	}
	p25_follow_call(&m->trunk.f, c, hal_millis());
	leave(&m->trunk.in_prov);
}

// The follower's tune hook (inside it, from either task): the request for the radio task, the frequency first
static void trunk_tune(uint32_t hz, uint8_t what, uint32_t id, void *ctx)
{
	p25_trunk_t *t = ctx;

	t->hz = hz;
	t->what = what;
	t->id = id;
	t->slot = what == P25_FOLLOW_TUNE_GROUP || what == P25_FOLLOW_TUNE_UNIT ? t->f.view.voice_slot :
		  P25_FOLLOW_SLOT_NONE;
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	t->want++;
}

// The follower's send hook (inside it, from either task): the burst for the radio task, the block first. A burst not
// yet sent is replaced (the follower sends one block at a time)
static bool trunk_send(uint32_t hz, const uint8_t blk[P25_TSBK_BYTES], void *ctx)
{
	p25_trunk_t *t = ctx;

	memcpy(t->burst, blk, P25_TSBK_BYTES);
	t->burst_hz = hz;
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	t->burst_want++;
	return true;
}

static const p25_follow_hooks_t follow_hooks = { trunk_tune, NULL, trunk_send };	// no fallback yet (p25-trunking.md 7)

// The follower's configuration from the codeplug's (p25-trunking.md 6), and the engine's: the system's NAC, our unit
// ID, trunking signaling on, what PTT calls. tx: the channel allows transmitting (its tag); the system's listen only
// and a missing unit ID or talk group keep the transmit side off. bad_crc: the channel's Accept invalid CRC
static void trunk_params(p25_trunk_t *t, const p25_trunk_cfg_t *l, bool tx, bool bad_crc, uint16_t rx_list,
			 p25_engine_cfg_t *cfg)
{
	p25_follow_cfg_t *c = &t->cfg;

	memset(c, 0, sizeof(*c));
	c->wacn = l->sys.wacn;		// the codeplug's "any" values are the follower's
	c->sysid = l->sys.sysid;
	c->nac = l->sys.cc_nac;
	if (l->sys.options & P25_TSYS_SKIP_ENC)
		c->flags |= P25_FOLLOW_SKIP_ENC;
	if (l->sys.options & P25_TSYS_PLAN_ONLY)
		c->flags |= P25_FOLLOW_PLAN_ONLY;
	if (l->follow_all)
		c->flags |= P25_FOLLOW_ALL_GROUPS;
	if (bad_crc)
		c->flags |= P25_FOLLOW_BAD_CRC;
	c->unit_id = (set.unit_id != 0 ? set.unit_id : l->unit_id) & 0xFFFFFFu;
	c->talk_group = l->talk_group;
	_Static_assert(P25_CP_GROUPS_MAX <= RADIO_P25_TRUNK_GROUPS, "the load's groups fit the follower's");
	memcpy(t->groups, l->groups, (size_t)l->ngroups * sizeof(t->groups[0]));
	t->nbase = l->ngroups;
	// W2WFP (w2wfp.md 26): the channel's RX group list read here when the load brought none (Open25's load reads the
	// same list: this is for a load that didn't)
	if (t->nbase == 0 && rx_list != 0) {
		static listen_list_t list;	// the radio task's
		contact_t k;
		if (codeplug_listen_list(rx_list, &list)) {
			for (uint8_t i = 0; i < list.count && t->nbase < RADIO_P25_TRUNK_GROUPS; i++) {
				if (codeplug_contact(list.contacts[i], &k) && k.type != CONTACT_PRIVATE && k.id != 0 && k.id <= 0xFFFFu)
					t->groups[t->nbase++] = (uint16_t)k.id;
			}
		}
	}
	c->ngroups = t->nbase;
	c->groups = t->groups;
	if (CONFIG_P25_TRUNK_TX && tx && !l->listen_only && c->unit_id != 0 && c->talk_group != 0)
		c->flags |= P25_FOLLOW_TX;
	if (l->sys.options & P25_TSYS_NO_REG)
		c->flags |= P25_FOLLOW_NO_REG;
	c->linger_ms = (l->sys.options & P25_TSYS_LINGER) ? 2000u : 0u;	// Open25: the next transmission from its start
	t->mot_auto = (l->sys.options & P25_TSYS_MOTOROLA) != 0;
	t->t_cc = 0;
	if (l->sys.options & P25_TSYS_SITE_SCAN)
		c->flags |= P25_FOLLOW_SITE_SCAN;
	t->roam_dbm = l->sys.roam_dbm;
	t->level_dbm = 0;
#if CONFIG_P25_PHASE2
	// Two-slot voice channels: the board's discriminator tap and the DMR voice path receive them
	if (board.baseband != NULL && board.baseband->rx_start != NULL && board.baseband->rx_read != NULL &&
	    board.vocoder != NULL)
		c->flags |= P25_FOLLOW_PHASE2;
#endif
	c->ncc = l->ctl_count;
	for (uint8_t i = 0; i < l->ctl_count; i++)
		t->cc[i] = (p25_follow_cc_t){ .hz = l->ctl[i].rx_hz, .tx_hz = l->ctl[i].tx_hz, .chan = l->ctl[i].chan,
					      .site = l->ctl_site[i] };
	c->cc = t->cc;
	c->iden_set = l->iden_set;
	for (uint8_t i = 0; i < P25_FOLLOW_IDENS; i++)
		t->iden[i] = (p25_follow_iden_t){ .base_hz = l->iden[i].base_hz, .spacing_hz = l->iden[i].spacing_hz,
						  .tx_off_hz = l->iden[i].tx_offset_hz, .slots = l->iden[i].slots,
						  .tdma = l->iden[i].type == P25_IDEN_TDMA };
	c->iden = t->iden;
	c->hold_ms = (uint32_t)l->sys.hold_s * 1000u;	// 0: no hold
	t->nogo_kept = false;
	if (nogo_full)
		c->flags |= P25_FOLLOW_BLOCKED;
	for (uint8_t i = 0; i < c->ncc; i++)
		if (nogo_has(t->cc[i].hz))
			c->flags |= P25_FOLLOW_BLOCKED;

	memset(cfg, 0, sizeof(*cfg));
	cfg->silence = SILENCE;
	cfg->rx_nac = cfg->tx_nac = l->sys.cc_nac;
	cfg->unit_id = c->unit_id;
	talk_lc(&cfg->tx_lc, false, l->talk_group);
	cfg->trunk = true;
}

#if CONFIG_P25_PHASE2
// ── Phase 2: a two-slot voice channel (docs/p25-phase2.md 4). The engine's air session closes, the board's
// discriminator tap opens, and the radio task feeds its samples to the Phase 2 receiver at every poll; our slot's voice
// frames go to the DMR voice path (as NXDN's do), paced so its queue doesn't overflow on the bursts' rhythm. Leaving,
// the tap closes and the engine opens again on the control channel. Receive only ──
#define P2_FIFO		32	// voice frames waiting for the voice path (640 ms), a power of two
#define P2_AHEAD	6	// handed to the voice path ahead of its playing, at most
#define P2_FRAME_MS	20
#define P2_TAIL_MS	200	// no frame for this long after the last: the voice path's call ends
static uint8_t p2_play = RADIO_P2_PLAY_FULL;	// Open25 (dev41rw): the debug link can change it (P2_TAP_PLAY)
#define P2_STALL_MS	100	// Open25 (dev31): no samples for this long on a visit: the tap is stalled (a half is 32 ms)

// Open25 (dev31): the platform's tap view and re-arm (platform/hrc7000/dmr_glue.c); none elsewhere
__attribute__((weak)) bool radio_tap_diag(radio_tap_diag_t *d)
{
	(void)d;
	return false;
}

__attribute__((weak)) void radio_tap_quiet_mic(bool on)
{
	(void)on;
}

__attribute__((weak)) bool radio_tap_rearm(void)
{
	return false;
}

static void count(const p25_engine_view_t *ev);

static struct {
	bool on;
	bool voice;		// the voice path has a call open
	bool heard;		// this visit heard a call (voice or MAC_PTT): MAC_IDLE now means it is over
	p25p2_rx_t rx;
	p25p2_call_t call;
	uint8_t fifo[P2_FIFO][P25P2_AMBE_BYTES];
	uint8_t fh, ft;
	uint8_t tokens;
	uint32_t t_tok, t_frame;
	// Open25 (dev31): the stall watch. t_start: the visit's start; t_samp: the last samples (or re-arm); t_poll: the
	// last poll; voice_ms, voice_halves: the first voice frame's time and the tap's halves then
	uint32_t t_start, t_samp, t_poll, voice_ms, voice_halves;
	uint32_t now;		// Open25 (dev42rw): the poll's time, for the receiver's hooks (the follower ticks with it)
	bool stalled, rearm_wait;
	radio_tap_diag_t at_start;
	p25_engine_cfg_t cfg;	// the engine's, to open it again
	p25_engine_hooks_t hooks;
	radio_p25_p2_stats_t st;
	int16_t buf[128];
} p2;

// Open25 (dev24): a one-shot capture of the tap's raw 8 kHz samples from the start of the next Phase 2 visit, for tuning
// the demodulator offline (tools/p25p2 replay --tap). Armed and read over the debug link (p2_tap.c); filled by the radio
// task, read only once done
static struct {
	volatile uint8_t state;		// P2_RAW_*
	uint16_t n;			// samples held
	uint8_t slot;
	uint32_t wacn, voice_hz;
	uint16_t sysid, nac, tg;
	int16_t s[P2_RAW_SAMPLES];
} p2raw;

void radio_p25_p2_raw_arm(void)
{
	p2raw.n = 0;
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	p2raw.state = P2_RAW_ARMED;
}

uint8_t radio_p25_p2_raw_info(radio_p25_p2_raw_t *out)
{
	out->state = p2raw.state;
	out->n = p2raw.n;
	out->slot = p2raw.slot;
	out->wacn = p2raw.wacn;
	out->sysid = p2raw.sysid;
	out->nac = p2raw.nac;
	out->voice_hz = p2raw.voice_hz;
	out->tg = p2raw.tg;
	return p2raw.state;
}

const int16_t *radio_p25_p2_raw_samples(void)
{
	return p2raw.state == P2_RAW_DONE ? p2raw.s : NULL;
}

static void p2_slot(const uint8_t dib[P25P2_SLOT_SYMS], uint8_t pos, int8_t isch_errs, void *ctx)
{
	(void)ctx;
#if CONFIG_DEBUGLINK
	p2_tap_put(dib, pos, isch_errs);	// both channels' slots, as received: the PC decodes (docs/p25-phase2.md 6)
#else
	(void)isch_errs;
#endif
	p25p2_call_slot(&p2.call, dib, pos, isch_errs);
}

static void p2_voice(const uint8_t frame[P25P2_AMBE_BYTES], void *ctx)
{
	p25_mem_t *m = ctx;

	p2.heard = true;
	if ((uint8_t)(p2.fh - p2.ft) >= P2_FIFO) {
		p2.st.drops++;
	} else {
		memcpy(p2.fifo[p2.fh & (P2_FIFO - 1)], frame, P25P2_AMBE_BYTES);
		p2.fh++;
	}
	p25_follow_p2_alive(&m->trunk.f, p2.now);
}

static void p2_mac(const uint8_t *pdu, uint8_t len, void *ctx)
{
	p25_mem_t *m = ctx;
	uint32_t now = p2.now;	// Open25 (dev42rw): the poll's, not a later one
	p25p2_ptt_t p;

	(void)len;
	switch (p25p2_mac_opcode(pdu)) {
	case P25P2_MAC_PTT:
		p2.heard = true;
		p25p2_ptt(pdu, &p);
		p25_follow_p2_ptt(&m->trunk.f, p.algid == P25P2_ALG_CLEAR || p.algid == 0, p.src, p.group, now);
		break;
	case P25P2_MAC_END_PTT:
		p25_follow_p2_end(&m->trunk.f, now);
		break;
	case P25P2_MAC_IDLE:
		// Idle before the call starts is the channel being set up; after it, the call is over
		if (p2.heard)
			p25_follow_p2_end(&m->trunk.f, now);
		break;
	case P25P2_MAC_ACTIVE:
	case P25P2_MAC_HANGTIME:
		p25_follow_p2_alive(&m->trunk.f, now);
		break;
	default:
		break;
	}
}

static const p25p2_rx_hooks_t p2_rx_hooks = { p2_slot, NULL, NULL };
static p25p2_call_hooks_t p2_call_hooks = { p2_voice, p2_mac, NULL };

static void p2_engine_back(p25_mem_t *m)
{
#if CONFIG_IMBE
	p25VoiceBegin(&m->voice);
#endif
	if (!p25_engine_begin(&m->eng, board.air, &p2.cfg, &p2.hooks, NULL))
		p2.st.engine_fail++;
	// The engine's counters start again with it
	memset(&call_base, 0, sizeof(call_base));
	memset(&air_base, 0, sizeof(air_base));
	rx_calls_base = tx_calls_base = filler_base = 0;
}

static void p2_voice_end(void)
{
	const dmr_voice_sink_t *s = ambeVoiceSink();

	if (p2.voice && s->end)
		s->end(s->ctx);
	p2.voice = false;
}

static bool p2_start(p25_mem_t *m, uint8_t slot)
{
	const hal_baseband_t *bb = board.baseband;
	const p25_follow_view_t *v = &m->trunk.f.view;
	static p25_engine_view_t ev;	// static: the radio task's stack is short (and this runs once a grant)

	p2.st.starts++;
	p2.st.slot = slot;
	p2.st.wacn = v->wacn;
	p2.st.sysid = v->sysid;
	p2.st.nac = v->nac;
	p2.st.voice_hz = v->voice_hz;
	p2.st.tg = v->unit_call ? 0 : v->tg;
	p25_engine_view(&m->eng, &ev);
	count(&ev);
	p2.cfg = m->eng.cfg;
	p2.hooks = m->eng.hooks;
	p25_engine_end(&m->eng);	// the provider calls nothing after its close: the follower is the radio task's now
#if CONFIG_IMBE
	p25VoiceEnd();
#endif
	if (bb == NULL || bb->rx_start == NULL || !bb->rx_start()) {
		p2.st.tap_fail++;
		p2_engine_back(m);
		return false;
	}
	p2_call_hooks.ctx = m;
	p25p2_rx_init(&p2.rx, &p2_rx_hooks);
	p25p2_call_init(&p2.call, &p2_call_hooks, slot, v->wacn, v->sysid, v->nac);
	p2.fh = p2.ft = 0;
	p2.voice = p2.heard = false;
	p2.tokens = P2_AHEAD;
	p2.t_tok = hal_millis();
	p2.t_start = p2.t_samp = p2.t_poll = p2.t_tok;
	p2.voice_ms = p2.voice_halves = 0;
	p2.stalled = p2.rearm_wait = false;
	if (!radio_tap_diag(&p2.at_start))
		memset(&p2.at_start, 0, sizeof(p2.at_start));
	radio_tap_quiet_mic(true);	// Open25 (dev40rw): the voice played without the mic PCM, which stops the copy
	ambeVoiceStart();
	p2.on = true;
	if (p2raw.state == P2_RAW_ARMED) {	// dev24: this visit's samples captured
		p2raw.slot = slot;
		p2raw.wacn = v->wacn;
		p2raw.sysid = v->sysid;
		p2raw.nac = v->nac;
		p2raw.voice_hz = v->voice_hz;
		p2raw.tg = v->unit_call ? 0 : v->tg;
		p2raw.n = 0;
		p2raw.state = P2_RAW_TAKING;
	}
	return true;
}

// The receiver's and the call's counters added to the totals as each visit ends
static void p2_add(radio_p25_p2_stats_t *o, const p25p2_rx_stats_t *r, const p25p2_call_stats_t *c)
{
	o->syncs += r->syncs;
	o->slots += r->slots;
	o->sf_known += r->sf_known;
	o->isch_bad += r->isch_bad;
	o->lost += r->lost;
	o->shifts += r->shifts;
	o->ours += c->ours;
	o->duid_bad += c->duid_bad;
	o->duid_guess += c->duid_guess;
	o->coasts += r->coasts;
	o->v4 += c->v4;
	o->v2 += c->v2;
	o->frames += c->frames;
	o->enc_frames += c->enc_frames;
	o->mac_ok += c->mac_ok;
	o->mac_rs += c->mac_rs;
	o->mac_crc += c->mac_crc;
	o->ptt += c->ptt;
	o->end += c->end;
	o->idle += c->idle;
}

// Leaving the voice channel. back: the engine opens again (not when P25 itself ends)
static void p2_stop(p25_mem_t *m, bool back)
{
	if (!p2.on)
		return;
	if (board.baseband != NULL && board.baseband->rx_stop != NULL)
		board.baseband->rx_stop();
	p2_voice_end();
	ambeVoiceStop();
	radio_tap_quiet_mic(false);
	p2_add(&p2.st, &p2.rx.st, &p2.call.st);
	if (p2raw.state == P2_RAW_TAKING)
		p2raw.state = p2raw.n ? P2_RAW_DONE : P2_RAW_ARMED;	// the visit ended first: what came is kept
	memset(&p2.rx.st, 0, sizeof(p2.rx.st));
	memset(&p2.call.st, 0, sizeof(p2.call.st));
	p2.on = false;
	if (back)
		p2_engine_back(m);
}

// Radio task, inside the follower: the tap's samples through the receiver, then the waiting frames to the voice path
static void p2_poll(uint32_t now)
{
	const dmr_voice_sink_t *s = ambeVoiceSink();
	uint16_t n;

	p2.now = now;
	for (uint8_t k = 0; k < 16 && (n = board.baseband->rx_read(p2.buf, (uint16_t)(sizeof(p2.buf) / 2))) != 0; k++) {
		p2.st.samples += n;
		if (p2raw.state == P2_RAW_TAKING) {
			uint16_t take = (uint16_t)(P2_RAW_SAMPLES - p2raw.n < n ? P2_RAW_SAMPLES - p2raw.n : n);

			memcpy(&p2raw.s[p2raw.n], p2.buf, take * sizeof(int16_t));
			p2raw.n = (uint16_t)(p2raw.n + take);
			if (p2raw.n >= P2_RAW_SAMPLES)
				p2raw.state = P2_RAW_DONE;
		}
		p25p2_rx_feed(&p2.rx, p2.buf, n);
		p2.t_samp = now;
		if (p2.rearm_wait) {
			p2.st.rearm_ok++;
			p2.rearm_wait = false;
		}
	}
	// Open25 (dev31): the stall watch. Samples stopped for P2_STALL_MS: the tap and the chip as they are now, once a
	// visit, then the copy set-up written again (every P2_STALL_MS while they stay away)
	if ((int32_t)(now - p2.t_poll) > (int32_t)p2.st.gap_max)
		p2.st.gap_max = now - p2.t_poll;
	p2.t_poll = now;
	if ((int32_t)(now - p2.t_samp) >= (int32_t)P2_STALL_MS) {	// Open25 (dev41rw): signed, no stall at a visit's start
		if (!p2.stalled) {
			p2.stalled = true;
			p2.st.stalls++;
			p2.st.stall_ms = now - p2.t_start;
			p2.st.voice_ms = p2.voice_ms;
			p2.st.voice_halves = p2.voice_halves;
			p2.st.at_start = p2.at_start;
			if (!radio_tap_diag(&p2.st.at_stall))
				memset(&p2.st.at_stall, 0, sizeof(p2.st.at_stall));
		}
		if (radio_tap_rearm()) {
			p2.st.rearms++;
			p2.rearm_wait = true;
		}
		p2.t_samp = now;
	}
	uint32_t steps = (now - p2.t_tok) / P2_FRAME_MS;

	if (steps) {
		p2.t_tok += steps * P2_FRAME_MS;
		p2.tokens = (uint8_t)(p2.tokens + steps > P2_AHEAD ? P2_AHEAD : p2.tokens + steps);
	}
	if (p2_play == RADIO_P2_PLAY_PC && p2.ft != p2.fh) {
		if (!p2.voice_ms) {
			radio_tap_diag_t d;

			p2.voice_ms = now - p2.t_start ? now - p2.t_start : 1;
			p2.voice_halves = radio_tap_diag(&d) ? d.halves : 0;
		}
		p2.st.drops += (uint8_t)(p2.fh - p2.ft);	// the PC plays them (from the tap)
		p2.ft = p2.fh;
	}
	while (p2.tokens && p2.ft != p2.fh) {
		if (!p2.voice) {
			if (s->begin)
				s->begin(NULL, s->ctx);
			p2.voice = true;
			p2.st.calls++;
			if (!p2.voice_ms) {
				radio_tap_diag_t d;

				p2.voice_ms = now - p2.t_start ? now - p2.t_start : 1;
				p2.voice_halves = radio_tap_diag(&d) ? d.halves : 0;
			}
		}
		if (p2_play == RADIO_P2_PLAY_FULL)
			s->frame(p2.fifo[p2.ft & (P2_FIFO - 1)], s->ctx);
		p2.ft++;
		p2.tokens--;
		p2.st.played++;
		p2.t_frame = now;
	}
	if (p2.voice && p2.ft == p2.fh && now - p2.t_frame > P2_TAIL_MS)
		p2_voice_end();
}

void radio_p25_p2_play_set(uint8_t mode)
{
	if (mode < RADIO_P2_PLAY_MODES)
		p2_play = mode;
}

uint8_t radio_p25_p2_play(void)
{
	return p2_play;
}

void radio_p25_p2_stats(radio_p25_p2_stats_t *out)
{
	*out = p2.st;
	out->on = p2.on;
	out->voice = p2.voice;
	if (p2.on)
		p2_add(out, &p2.rx.st, &p2.call.st);	// the visit in progress
}

void radio_p25_p2_reset_stats(void)
{
	memset(&p2.st, 0, sizeof(p2.st));
	memset(&p2.rx.st, 0, sizeof(p2.rx.st));
	memset(&p2.call.st, 0, sizeof(p2.call.st));
}
#endif

// Radio task: a retune the follower asked is carried out (the receiver, the engine's squelch for a group call, the
// engine told), then the follower is told and ticked. From begin and every tick
static void trunk_service(p25_mem_t *m)
{
	static const subtone_t no_tone = { TONE_NONE, 0 };
	p25_trunk_t *t = &m->trunk;
	uint32_t now = hal_millis();

	if (t->done != t->want) {
		uint8_t want = t->want;

		__atomic_signal_fence(__ATOMIC_SEQ_CST);
		uint32_t hz = t->hz;
		p25_engine_cfg_t c = m->eng.cfg;

		// Open25: a group call the follower took is played from its first voice frame: the grant was checked, and the
		// follower leaves a call whose link control names another group. Only our own talk call keeps the gate
		c.rx_tgid = t->what == P25_FOLLOW_TUNE_TALK ? (uint16_t)t->id : 0u;
		t->done = want;
#if CONFIG_P25_PHASE2
		uint8_t slot = t->slot;

		p2_stop(m, true);	// off a two-slot channel: the engine is back before the retune
#endif
		// A frequency the radio can't receive stays untuned: the follower hears nothing there and moves on
		if (hz != 0 && board_in_band(hz, false) && !radio_listen_band(hz)) {
			board.radio->rx(hz, RADIO_BW_12K5, &no_tone);
		} else {
			stats.trunk_untuned++;
		}
		stats.trunk_retunes++;
#if CONFIG_P25_PHASE2
		if (slot == P25_FOLLOW_SLOT_NONE || !p2_start(m, slot))
#endif
		{
			p25_engine_set(&m->eng, &c);
			p25_engine_retuned(&m->eng);
		}
		t->owed = true;
	}
	if (!enter(&t->in_radio, &t->in_prov))
		return;
	if (t->owed) {
		t->owed = false;
		p25_follow_retuned(&t->f, now);
	}
	if (t->talk_end) {
		t->talk_end = false;
		p25_follow_talk_end(&t->f, now);
	}
	if (t->ptt_done != t->ptt_seq) {
		t->ptt_done = t->ptt_seq;
		p25_follow_ptt(&t->f, t->ptt, now);
	}
#if CONFIG_P25_PHASE2
	if (p2.on)
		p2_poll(now);
#endif
	p25_follow_level(&t->f, t->level_dbm, now);
	p25_follow_tick(&t->f, now);
	// Open25: the Motorola switch from the codeplug, 5 s after a control channel is first held (not during start-up)
	if (t->mot_auto && !p25_tsbk_motorola_on()) {
		if (t->f.view.state == P25_FOLLOW_CONTROL && !t->t_cc)
			t->t_cc = now ? now : 1u;
		if (t->t_cc && now - t->t_cc >= 5000u)
			p25_tsbk_motorola(true);
	}
	leave(&t->in_radio);
	// The copy other tasks read (radio_p25_trunk_view); the provider's task may be writing the follower's view, which
	// p25_follow_view waits out
	tview.seq++;
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	p25_follow_view(&t->f, &tview.v);
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	tview.seq++;
	if (tview.v.reg == P25_REG_BLOCKED && !t->nogo_kept)
		nogo_keep(t);
}

bool radio_p25_tg_lockout(uint16_t tg, bool on)
{
	uint8_t free_at = RADIO_P25_LOCKOUTS;

	if (!tg)
		return false;
	for (uint8_t i = 0; i < RADIO_P25_LOCKOUTS; i++) {
		if (tg_lockout[i] == tg) {
			if (!on)
				tg_lockout[i] = 0;
			return true;
		}
		if (!tg_lockout[i] && free_at == RADIO_P25_LOCKOUTS)
			free_at = i;
	}
	if (!on)
		return true;
	if (free_at == RADIO_P25_LOCKOUTS)
		return false;
	tg_lockout[free_at] = tg;
	if (tg_hold == tg)
		tg_hold = 0;
	return true;
}

bool radio_p25_tg_locked(uint16_t tg)
{
	for (uint8_t i = 0; tg && i < RADIO_P25_LOCKOUTS; i++)
		if (tg_lockout[i] == tg)
			return true;
	return false;
}

void radio_p25_tg_clear_lockouts(void)
{
	for (uint8_t i = 0; i < RADIO_P25_LOCKOUTS; i++)
		tg_lockout[i] = 0;
}

uint8_t radio_p25_tg_lockouts(uint16_t out[RADIO_P25_LOCKOUTS])
{
	uint8_t n = 0;

	for (uint8_t i = 0; i < RADIO_P25_LOCKOUTS; i++) {
		uint16_t tg = tg_lockout[i];

		if (tg)
			out[n++] = tg;
	}
	return n;
}

void radio_p25_tg_hold(uint16_t tg)
{
	tg_hold = tg;
}

uint16_t radio_p25_tg_held(void)
{
	return tg_hold;
}

uint16_t radio_p25_tg_last(void)
{
	radio_p25_trunk_view_t v;

	radio_p25_trunk_view(&v);
	return v.v.unit_call ? 0 : v.v.tg;
}

// Open25 (dev28): a zone scan's talk groups per trunked system (radio_p25.h). Radio task only. A set's groups only
// grow while the scan runs: the follower (the provider's task too) reads them through cfg.groups, each put before the
// count that shows it
static struct {
	uint16_t number;		// the system's number + 1 (0: free)
	bool all;			// a channel follows every group
	uint8_t n;
	uint16_t g[RADIO_P25_SCAN_GROUPS];
} scan_sys[RADIO_P25_SCAN_SYSTEMS];
_Static_assert(RADIO_P25_SCAN_GROUPS <= 255, "cfg.ngroups is 8-bit");
static p25_trunk_groups_t scan_load;	// static: a frame of its own (p25_codeplug.c list_groups)
static uint8_t own_n;			// the running channel's own count, while cfg.groups is a scan set
static bool own_all;

static void scan_put(uint8_t i, uint16_t tg)
{
	if (tg == 0)
		return;
	for (uint8_t k = 0; k < scan_sys[i].n; k++)
		if (scan_sys[i].g[k] == tg)
			return;
	if (scan_sys[i].n < RADIO_P25_SCAN_GROUPS) {
		scan_sys[i].g[scan_sys[i].n] = tg;
		__atomic_signal_fence(__ATOMIC_SEQ_CST);
		scan_sys[i].n++;
	}
}

static int scan_find(uint16_t number)
{
	for (uint8_t i = 0; number && i < RADIO_P25_SCAN_SYSTEMS; i++)
		if (scan_sys[i].number == number)
			return i;
	return -1;
}

// The running follower listens for set i when it runs that system: its own channel's groups go in first
static void scan_apply(uint8_t i)
{
	p25_follow_cfg_t *c;

	if (mem == NULL || !trunk || trunk_no != scan_sys[i].number)
		return;
	c = &mem->trunk.cfg;
	if (c->groups != scan_sys[i].g) {
		own_n = c->ngroups;
		own_all = (c->flags & P25_FOLLOW_ALL_GROUPS) != 0;
		scan_put(i, c->talk_group);
		for (uint8_t k = 0; k < own_n; k++)
			scan_put(i, mem->trunk.groups[k]);
		scan_sys[i].all = scan_sys[i].all || own_all;
		c->groups = scan_sys[i].g;
	}
	c->ngroups = scan_sys[i].n;
	if (scan_sys[i].all)
		c->flags |= P25_FOLLOW_ALL_GROUPS;
	stats.scan_groups = c->ngroups;
}

void radio_p25_scan_reset(void)
{
	// A follower still on a set goes back to its own channel's groups
	if (mem != NULL && trunk && scan_find(trunk_no) >= 0 && mem->trunk.cfg.groups == scan_sys[scan_find(trunk_no)].g) {
		p25_follow_cfg_t *c = &mem->trunk.cfg;

		c->ngroups = own_n;
		__atomic_signal_fence(__ATOMIC_SEQ_CST);
		c->groups = mem->trunk.groups;
		if (!own_all)
			c->flags &= (uint16_t)~P25_FOLLOW_ALL_GROUPS;
		stats.scan_groups = own_n;
	}
	memset(scan_sys, 0, sizeof(scan_sys));
}

void radio_p25_scan_add(uint16_t number, const channel_t *ch)
{
	uint16_t sys = (uint16_t)(ch->system + 1u);
	int i;

	if (ch->kind != CODEPLUG_KIND_P25_TRUNK)
		return;
	i = scan_find(sys);
	for (uint8_t k = 0; i < 0 && k < RADIO_P25_SCAN_SYSTEMS; k++)
		if (scan_sys[k].number == 0) {
			scan_sys[k].number = sys;
			i = k;
		}
	if (i < 0 || !p25_trunk_groups(number, ch, &scan_load))
		return;
	scan_put((uint8_t)i, scan_load.talk_group);
	for (uint8_t k = 0; k < scan_load.ngroups; k++)
		scan_put((uint8_t)i, scan_load.groups[k]);
	scan_sys[i].all = scan_sys[i].all || scan_load.follow_all;
	scan_apply((uint8_t)i);
}

void radio_p25_trunk_view(radio_p25_trunk_view_t *out)
{
	uint8_t seq;

	do {
		seq = tview.seq;
		__atomic_signal_fence(__ATOMIC_SEQ_CST);
		out->v = tview.v;
		__atomic_signal_fence(__ATOMIC_SEQ_CST);
	} while ((seq & 1u) || seq != tview.seq);
	out->seq = seq;
	out->on = trunk;
	out->retunes = stats.trunk_retunes;
	out->untuned = stats.trunk_untuned;
	out->skips = stats.trunk_skips;
	out->tx = trunk && ttx;
	out->bursts = stats.trunk_bursts;
	out->burst_refused = stats.trunk_burst_refused;
}

bool radio_p25_trunk_tx(void)
{
	return radio_p25_trunked() && ttx;
}

uint8_t radio_p25_trunk_ptt(bool down)
{
	// By P25_TALK_*
	static const uint8_t WHY[] = { RADIO_TRUNK_WHY_NONE, RADIO_TRUNK_WHY_OFF, RADIO_TRUNK_WHY_NO_CC, RADIO_TRUNK_WHY_NOT_REG,
				       RADIO_TRUNK_WHY_BLOCKED };
	p25_trunk_t *t;
	uint8_t why = RADIO_TRUNK_WHY_OFF;

	if (!radio_p25_trunked())
		return why;
	t = &mem->trunk;
	if (down) {
		why = WHY[p25_follow_can_talk(&tview.v, t->cfg.flags)];
		twhy = why;
		if (why != RADIO_TRUNK_WHY_NONE)
			return why;
	}
	// The follower takes it at the radio task's next turn inside it (trunk_service)
	t->ptt = down;
	t->ptt_seq++;
	return RADIO_TRUNK_WHY_NONE;
}

uint8_t radio_p25_trunk_talk(uint32_t *hz)
{
	p25_trunk_t *t;

	if (!radio_p25_trunked())
		return RADIO_P25T_FAIL;
	t = &mem->trunk;
	if (t->ptt_done != t->ptt_seq)
		return RADIO_P25T_WAIT;		// PTT not yet with the follower
	switch (tview.v.req) {
	case P25_REQ_WAIT:
	case P25_REQ_QUEUED:
		return RADIO_P25T_WAIT;
	case P25_REQ_TALK:
		if (t->done != t->want || t->owed)
			return RADIO_P25T_WAIT;	// the receiver not yet on the voice channel
		*hz = tview.v.talk_hz;
		return RADIO_P25T_GO;
	case P25_REQ_DENIED:
		twhy = RADIO_TRUNK_WHY_DENIED;
		break;
	case P25_REQ_NO_CHAN:
		twhy = RADIO_TRUNK_WHY_NO_CHAN;
		break;
	case P25_REQ_TIMEOUT:
		twhy = RADIO_TRUNK_WHY_NO_ANSWER;
		break;
	default:
		// Not taken (the follower lost the control channel or the registration meanwhile, or blocked the system)
		twhy = tview.v.reg == P25_REG_BLOCKED ? RADIO_TRUNK_WHY_BLOCKED :
		       tview.v.state == P25_FOLLOW_HUNT ? RADIO_TRUNK_WHY_NO_CC : RADIO_TRUNK_WHY_NOT_REG;
		break;
	}
	return RADIO_P25T_FAIL;
}

void radio_p25_trunk_talk_end(void)
{
	if (radio_p25_trunked())
		mem->trunk.talk_end = true;
}

uint32_t radio_p25_trunk_burst_hz(void)
{
	p25_trunk_t *t;

	if (!radio_p25_trunked())
		return 0;
	t = &mem->trunk;
	return tview.v.reg != P25_REG_BLOCKED && tview.v.sys_ok && t->burst_done != t->burst_want ? t->burst_hz : 0;
}

// The NAC we send: the system's, or the one the control channel was heard on where the system's is any
static void trunk_tx_nac(p25_mem_t *m)
{
	if (m->eng.cfg.tx_nac == P25_NAC_ANY && tview.v.nac != 0 && tview.v.nac != P25_NAC_ANY) {
		p25_engine_cfg_t c = m->eng.cfg;

		c.tx_nac = tview.v.nac;
		p25_engine_set(&m->eng, &c);
	}
}

bool radio_p25_trunk_burst_start(void)
{
	p25_trunk_t *t;
	uint8_t want;

	if (!radio_p25_trunked())
		return false;
	t = &mem->trunk;
	if (tview.v.reg == P25_REG_BLOCKED || !tview.v.sys_ok) {
		t->burst_done = t->burst_want;
		return false;
	}
	want = t->burst_want;
	trunk_tx_nac(mem);
	bool ok = p25_engine_tx_burst(&mem->eng, t->burst);
	t->burst_done = want;
	if (ok)
		stats.trunk_bursts++;
	else
		stats.trunk_burst_refused++;
	return ok;
}

void radio_p25_trunk_burst_drop(void)
{
	if (radio_p25_trunked()) {
		mem->trunk.burst_done = mem->trunk.burst_want;
		stats.trunk_burst_refused++;
	}
}
#endif

static bool stored_params_valid(const channel_t *ch, uint16_t number)
{
#if CONFIG_CPS_RFKV_ONLY
	p25_conv_t conv;
	// A refused stored tag must not fall through to the temporary/VFO defaults.
	if (number != 0 && ch->kind == CODEPLUG_KIND_P25)
		return p25_conv_params(number, ch, &conv);
#else
	(void)ch;
	(void)number;
#endif
	return true;
}

static bool begin(const channel_t *ch, uint16_t number, uint32_t own_id);

bool radio_p25_begin(const channel_t *ch, uint16_t number, uint32_t own_id)
{
#if CONFIG_P25_TRUNK	// the builds with a clock here (the conventional-only host tests have none)
	uint32_t t_begin = hal_millis();
	bool ok = begin(ch, number, own_id);

	stats.begin_ms = hal_millis() - t_begin;
	if (stats.begin_ms > stats.begin_ms_max)
		stats.begin_ms_max = stats.begin_ms;
	return ok;
#else
	return begin(ch, number, own_id);
#endif
}

// radio_p25_begin's work (timed above)
static bool begin(const channel_t *ch, uint16_t number, uint32_t own_id)
{
	p25_engine_cfg_t cfg;
	static const p25_engine_hooks_t no_voice;
	const p25_engine_hooks_t *hooks = &no_voice;

	radio_p25_end();
	stats.begins++;
	if (!stored_params_valid(ch, number)) {
		stats.begin_fails++;
		return false;
	}
	mem = mem_get();
	if (mem == NULL || board.air == NULL || p25_engine_fit(board.air) == 0) {
		mem = NULL;
		stats.begin_fails++;
		return false;
	}
#if CONFIG_P25_TRUNK
	p25_engine_hooks_t th;

	trunk = ch->kind == CODEPLUG_KIND_P25_TRUNK;
	if (trunk) {
		// The codeplug's set-up goes where the voice path's memory will be: read and turned into the follower's
		// before that starts
		if (!p25_trunk_load(number, ch, &mem->load)) {
			trunk = false;
			mem = NULL;
			stats.begin_fails++;
			return false;
		}
		trunk_params(&mem->trunk, &mem->load, !ch->rx_only, ch->accept_bad_crc, ch->listen_list, &cfg);
		trunk_no = (uint16_t)(ch->system + 1u);
		{
			const p25_follow_mem_t *m = trunk_mem_find(trunk_no);

			if (m != NULL) {
				trunk_seed = *m;
				mem->trunk.cfg.mem = &trunk_seed;
			}
		}
		stats.scan_groups = mem->trunk.cfg.ngroups;
		{
			int i = scan_find(trunk_no);	// Open25 (dev28): a zone scan's stop for the whole system

			if (i >= 0)
				scan_apply((uint8_t)i);
		}
		mem->trunk.cfg.lockout = tg_lockout;
		mem->trunk.cfg.nlockout = RADIO_P25_LOCKOUTS;
		mem->trunk.cfg.hold_only = &tg_hold;
		ttx = (mem->trunk.cfg.flags & P25_FOLLOW_TX) != 0;
	} else
#endif
		radio_p25_params(ch, number, own_id, &cfg);
#if CONFIG_IMBE
	p25VoiceBegin(&mem->voice);
	hooks = p25VoiceHooks();
#endif
	conv_hz = ch->rx_hz;
	conv_tx_hz = ch->tx_hz;
#if CONFIG_P25_TRUNK
	if (trunk) {
		p25_trunk_t *t = &mem->trunk;

		th = *hooks;
		th.rx_unit = trunk_unit;
		th.rx_call = trunk_call;
		hooks = &th;
		t->want = t->done = 0;
		t->burst_want = t->burst_done = 0;
		t->ptt = t->talk_end = false;
		t->ptt_seq = t->ptt_done = 0;
		twhy = RADIO_TRUNK_WHY_NONE;
		t->owed = false;
		t->in_prov = t->in_radio = 0;
		memset(&tview, 0, sizeof(tview));
		// Before the engine: its first unit may come at once. Its first tune is carried out below
		p25_follow_begin(&t->f, &t->cfg, &follow_hooks, t, hal_millis());
	}
#endif
	if (!p25_engine_begin(&mem->eng, board.air, &cfg, hooks, NULL)) {
#if CONFIG_P25_TRUNK
		if (trunk)
			p25_follow_end(&mem->trunk.f);
		trunk = false;
#endif
#if CONFIG_IMBE
		p25VoiceEnd();
#endif
		mem = NULL;
		stats.begin_fails++;
		return false;
	}
#if CONFIG_P25_TRUNK
	if (trunk)
		trunk_service(mem);
#endif
	memset(&call_base, 0, sizeof(call_base));
	memset(&air_base, 0, sizeof(air_base));
	rx_calls_base = tx_calls_base = filler_base = 0;
	return true;
}

// The engine's counters into ours; they restart with each engine, so ours add what moved since the last look
static void count(const p25_engine_view_t *ev)
{
	const p25_call_stats_t *c = &mem->eng.rx.stats;
	const air_session_stats_t *a = &mem->eng.session.stats;

	stats.rx_calls += ev->rx_calls - rx_calls_base;
	stats.tx_calls += ev->tx_calls - tx_calls_base;
	stats.tx_filler += ev->tx_filler - filler_base;
	rx_calls_base = ev->rx_calls;
	tx_calls_base = ev->tx_calls;
	filler_base = ev->tx_filler;

	stats.units += c->units - call_base.units;
	stats.voice += c->voice - call_base.voice;
	stats.voice_bad += c->voice_bad - call_base.voice_bad;
	stats.voice_bits += c->voice_bits - call_base.voice_bits;
	stats.lc_fail += c->lc_fail - call_base.lc_fail;
	stats.es_fail += c->es_fail - call_base.es_fail;
	stats.rx_chunks += a->rx_chunks - air_base.rx_chunks;
	stats.tx_underruns += a->tx_underruns - air_base.tx_underruns;
	stats.tx_syms += a->tx_syms - air_base.tx_syms;
	call_base = *c;
	air_base = *a;
}

void radio_p25_end(void)
{
	p25_engine_view_t ev;

	if (mem == NULL) {
		return;
	}
#if CONFIG_P25_PHASE2
	p2_stop(mem, false);
#endif
	p25_engine_end(&mem->eng);	// the provider calls nothing after its close (closing twice is nothing)
	p25_engine_view(&mem->eng, &ev);
	count(&ev);
	if (!radio_p25_trunked())
		conv_keep();
#if CONFIG_P25_TRUNK
	if (trunk) {
		p25_follow_mem_t m;

		p25_follow_memory(&mem->trunk.f, &m, hal_millis());
		trunk_mem_keep(trunk_no, &m);
		p25_follow_end(&mem->trunk.f);
		trunk = false;
		tview.seq++;
		tview.v.state = P25_FOLLOW_OFF;
		tview.seq++;
	}
#endif
#if CONFIG_IMBE
	p25VoiceEnd();
#endif
	mem = NULL;			// the memory goes back (a lending vocoder rebuilds its state at its next call)
}

bool radio_p25_running(void)
{
	return mem != NULL;
}

void radio_p25_retuned(void)
{
	if (mem != NULL) {
		p25_engine_retuned(&mem->eng);
	}
}

void radio_p25_apply(const channel_t *ch, uint16_t number, uint32_t own_id)
{
	p25_engine_cfg_t cfg;

	if (mem == NULL || p25_engine_tx_state(&mem->eng) != AIR_TX_IDLE || radio_p25_trunked()) {
		return;		// (a trunked channel's parameters are its system's, and the follower sets the squelch)
	}
	if (!stored_params_valid(ch, number)) {
		radio_p25_end();
		return;
	}
	radio_p25_params(ch, number, own_id, &cfg);
	p25_engine_set(&mem->eng, &cfg);
}

// What the screen shows of the parameters: the NAC heard and what PTT calls. Those in force while the engine runs (a
// stored channel's own), else the settings
static void settings_view(radio_p25_view_t *n)
{
	radio_p25_settings_t s = set;

	if (mem != NULL)
		cfg_settings(&mem->eng.cfg, &s);
	n->rx_nac = s.rx_nac;
	n->talk = s.tx_dst;
	if (s.unit_call)
		n->flags |= RADIO_P25_TALK_UNIT;
}

bool radio_p25_poll(radio_p25_view_t *v)
{
	p25_engine_view_t ev;
	radio_p25_view_t n;

	if (mem == NULL) {
		n = *v;		// the last call heard stays
		n.flags = 0;
		n.tx = AIR_TX_IDLE;
		n.trunk = RADIO_P25_TRUNK_OFF;
		settings_view(&n);
		bool changed = memcmp(&n, v, sizeof(n)) != 0;
		*v = n;
		return changed;
	}
#if CONFIG_P25_TRUNK
	if (trunk)
		trunk_service(mem);
#endif
#if CONFIG_IMBE
	p25VoicePoll();
#endif
	p25_engine_view(&mem->eng, &ev);
	count(&ev);
	memset(&n, 0, sizeof(n));
	n.flags = RADIO_P25_ON;
	if (ev.rx_active) {
		n.flags |= RADIO_P25_RX;
		if (ev.rx_played)
			n.flags |= RADIO_P25_PLAYED;
	}
#if CONFIG_P25_PHASE2
	if (p2.on && p2.voice) {
		n.flags |= RADIO_P25_RX | RADIO_P25_PLAYED;
		if (p2.call.enc)
			n.flags |= RADIO_P25_ENC;
	}
#endif
	if ((ev.rx.have_alg && ev.rx.algid != P25_ALGID_CLEAR) ||
	    (ev.rx.have_lc && ev.rx.lc.encrypted))
		n.flags |= RADIO_P25_ENC;
	if (ev.rx.late)
		n.flags |= RADIO_P25_LATE;
	bool unit = ev.rx.have_lc && ev.rx.lc.lcf == P25_LCF_UNIT;
	if (unit)
		n.flags |= RADIO_P25_UNIT;
	n.tx = ev.tx;
	n.nac = ev.rx.nac;
	n.src = ev.rx.have_lc ? ev.rx.lc.src : 0;
	n.dst = unit ? ev.rx.lc.dst : ev.rx.lc.tgid;
#if CONFIG_P25_TRUNK
	if (trunk) {
		n.trunk = tview.v.state;
		if (ttx)
			n.flags |= RADIO_P25_TRUNK_TX;
		n.treg = tview.v.reg;
		n.treq = tview.v.req;
		n.twhy = twhy;
		// On the voice channel before the call's fields are in: the grant's
		if (n.trunk == RADIO_P25_TRUNK_VOICE && !ev.rx_active) {
			n.dst = tview.v.unit_call ? tview.v.dst : tview.v.tg;
			if (tview.v.unit_call)
				n.flags |= RADIO_P25_UNIT;
		}
		// The caller before the voice's link control gives it: the grant's
		if (n.trunk == RADIO_P25_TRUNK_VOICE && n.src == 0 &&
		    n.dst == (tview.v.unit_call ? tview.v.dst : tview.v.tg))
			n.src = tview.v.src;
	}
#endif
	// The names the radio task looked up stay until it looks up others
	n.named_dst = v->named_dst;
	n.named_src = v->named_src;
	memcpy(n.dst_name, v->dst_name, sizeof n.dst_name);
	memcpy(n.src_name, v->src_name, sizeof n.src_name);
	settings_view(&n);
	bool changed = memcmp(&n, v, sizeof(n)) != 0;
	*v = n;
	return changed;
}

// The voice path encodes the mic from the header on, so the first voice frames are ready when the engine asks
static void voice_tx(bool on)
{
#if CONFIG_IMBE
	p25VoiceTx(on);
#else
	(void)on;
#endif
}

// W2WFP (w2wfp.md 26): the scan's talk groups, followed with the channel's own and its RX group list's; n 0 ends the
// scan. Radio task. The provider's task reads the list at a grant: the new entries go in before the count that shows them
void radio_p25_trunk_scan(const uint16_t *ids, uint8_t n)
{
#if CONFIG_P25_TRUNK
	if (mem == NULL || !trunk)
		return;
	p25_trunk_t *t = &mem->trunk;
	if (t->cfg.groups != t->groups)
		return;	// Open25's zone scan of the whole system has the follower: its set, not this list
	uint8_t k = t->nbase;
	t->cfg.ngroups = k;
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	for (uint8_t i = 0; i < n && k < RADIO_P25_TRUNK_GROUPS; i++) {
		bool have = ids[i] == 0 || ids[i] == t->cfg.talk_group;
		for (uint8_t j = 0; j < k && !have; j++)
			have = t->groups[j] == ids[i];
		if (!have)
			t->groups[k++] = ids[i];
	}
	__atomic_signal_fence(__ATOMIC_SEQ_CST);
	t->cfg.ngroups = k;
#else
	(void)ids;
	(void)n;
#endif
}

bool radio_p25_trunked(void)
{
#if CONFIG_P25_TRUNK
	return mem != NULL && trunk;
#else
	return false;
#endif
}

bool radio_p25_tx_prepare(void)
{
	if (mem == NULL || p25_no_tx()) {
		return false;
	}
#if CONFIG_P25_TRUNK
	// On a trunked channel only on the voice channel granted to us
	if (trunk) {
		if (tview.v.req != P25_REQ_TALK || tview.v.reg == P25_REG_BLOCKED) {
			return false;
		}
		trunk_tx_nac(mem);
	}
#endif
	if (!p25_engine_tx_prepare(&mem->eng)) {
		return false;
	}
	voice_tx(true);
	return true;
}

bool radio_p25_tx_go(void)
{
	return mem != NULL && p25_engine_tx_go(&mem->eng);
}

void radio_p25_tx_stop(void)
{
	if (mem != NULL) {
		voice_tx(false);	// the engine fills the LDU on air with silence
		p25_engine_tx_stop(&mem->eng);
	}
}

void radio_p25_tx_abort(void)
{
	if (mem != NULL) {
		voice_tx(false);
		p25_engine_tx_abort(&mem->eng);
	}
}

uint8_t radio_p25_tx_state(void)
{
	return mem != NULL ? (uint8_t)p25_engine_tx_state(&mem->eng) : (uint8_t)AIR_TX_IDLE;
}

void radio_p25_tx_clear(void)
{
	if (mem != NULL) {
		voice_tx(false);
		p25_engine_tx_clear(&mem->eng);
	}
}

const radio_air_ops_t radio_p25_air = {
	radio_p25_running, p25_no_tx, radio_p25_tx_prepare, radio_p25_tx_go, radio_p25_tx_stop, radio_p25_tx_abort,
	radio_p25_tx_state, radio_p25_tx_clear,
};

#ifndef HAL_VOCODER_LEND_BYTES
void *radio_p25_idle_mem(size_t *len)
{
	*len = sizeof(own_mem);
	return mem == NULL ? &own_mem : NULL;
}
#endif

void radio_p25_stats(radio_p25_stats_t *out)
{
	*out = stats;
}

void radio_p25_reset_stats(void)
{
	memset(&stats, 0, sizeof(stats));
}

#endif	// CONFIG_P25

// Open25 (dev32): the receiver's level for a trunked channel's site scan (radio task): the system's roam level, else
// the radio's
void radio_p25_level(int16_t dbm, int16_t radio_roam_dbm)
{
#if CONFIG_P25_TRUNK
	if (mem == NULL || !trunk)
		return;
	p25_trunk_t *t = &mem->trunk;
	t->cfg.roam_dbm = t->roam_dbm != 0 ? t->roam_dbm : radio_roam_dbm;
	t->level_dbm = dbm;
#else
	(void)dbm;
	(void)radio_roam_dbm;
#endif
}
