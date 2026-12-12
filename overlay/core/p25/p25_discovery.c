// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
#include "config.h"
#if CONFIG_P25_DISCOVERY
#include "p25_discovery.h"
#include "air/air_session.h"
#include <string.h>

static p25_discovery_status_t status;
static p25_discovery_site_t sites[P25_DISCOVERY_MAX];
static p25_discovery_detail_t details[P25_DISCOVERY_DETAILS];
static unsigned used;
static struct {
	p25_discovery_site_t site;
	p25_discovery_detail_t detail[32];
	unsigned n, dropped;
	bool net, rfss, nac, conflict;
} candidate;
static air_session_t session;
static p25_rx_t rx;
static uint8_t frame[P25_UNIT_BYTES_MAX];
static const hal_air_t *provider;
static hal_air_t receive_only;
static bool signal;

static uint32_t fit_rx(const air_profile_t *p)
{
	return provider->fit(p) & ~((uint32_t)AIR_FIT_TX);
}

static bool same_detail(const p25_discovery_detail_t *a, const p25_discovery_detail_t *b)
{
	if (a->kind != b->kind) return false;
	if (a->kind == P25_TSBK_IDEN) return a->u.plan.id == b->u.plan.id;
	if (a->kind == P25_TSBK_ADJ)
		return a->u.neighbor.sysid == b->u.neighbor.sysid && a->u.neighbor.rfss == b->u.neighbor.rfss &&
		       a->u.neighbor.site == b->u.neighbor.site;
	return a->u.secondary.rfss == b->u.secondary.rfss && a->u.secondary.site == b->u.secondary.site &&
	       a->u.secondary.ch[0] == b->u.secondary.ch[0] && a->u.secondary.ch[1] == b->u.secondary.ch[1];
}

static void add_detail(p25_discovery_detail_t d)
{
	for (unsigned i = 0; i < candidate.n; ++i)
		if (same_detail(&candidate.detail[i], &d)) { candidate.detail[i] = d; return; }
	if (candidate.n < sizeof candidate.detail / sizeof candidate.detail[0])
		candidate.detail[candidate.n++] = d;
	else ++candidate.dropped;
}

static void block(const uint8_t *blk, const p25_rx_unit_t *u)
{
	p25_tsbk_t m;
	p25_discovery_site_t *s = &candidate.site;
	bool parsed = p25_tsbk_parse(blk, &m);
	if (m.prot) return;
	if (candidate.nac && s->nac != u->nac) { candidate.conflict = true; return; }
	candidate.nac = true;
	s->nac = u->nac;
	if (s->valid != UINT16_MAX) ++s->valid;
	if (u->rssi_dbm && (!s->rssi || u->rssi_dbm > s->rssi)) s->rssi = u->rssi_dbm;
	__atomic_store_n(&signal, true, __ATOMIC_RELEASE);
	if (!parsed) return;
	switch (m.kind) {
	case P25_TSBK_NET:
		if ((candidate.net || candidate.rfss) && s->sysid != m.u.net.sysid) candidate.conflict = true;
		if (candidate.net && s->wacn != m.u.net.wacn) candidate.conflict = true;
		s->wacn = m.u.net.wacn; s->sysid = m.u.net.sysid; s->lra = m.u.net.lra;
		s->channel = m.u.net.ch; s->ssc = m.u.net.ssc; candidate.net = true;
		break;
	case P25_TSBK_RFSS:
		if ((candidate.net || candidate.rfss) && s->sysid != m.u.site.sysid) candidate.conflict = true;
		if (candidate.rfss && (s->rfss != m.u.site.rfss || s->site != m.u.site.site)) candidate.conflict = true;
		s->sysid = m.u.site.sysid; s->rfss = m.u.site.rfss; s->site = m.u.site.site;
		s->lra = m.u.site.lra; s->channel = m.u.site.ch; s->ssc = m.u.site.ssc; candidate.rfss = true;
		break;
	case P25_TSBK_IDEN:
		add_detail((p25_discovery_detail_t){ .kind = m.kind, .u.plan = m.u.iden }); break;
	case P25_TSBK_ADJ:
		add_detail((p25_discovery_detail_t){ .kind = m.kind, .u.neighbor = {
			m.u.site.sysid, m.u.site.ch, m.u.site.rfss, m.u.site.site, m.u.site.lra, m.u.site.ssc } }); break;
	case P25_TSBK_SCCB:
		add_detail((p25_discovery_detail_t){ .kind = m.kind, .u.secondary = {
			{m.u.sccb.ch[0], m.u.sccb.ch[1]}, m.u.sccb.rfss, m.u.sccb.site } }); break;
	default: break;
	}
}

static void unit(const p25_rx_unit_t *u, void *ctx)
{
	(void)ctx;
	uint8_t blk[P25_TSBK_BYTES];
	if (u->nid_errs < 0) return;
	if (u->duid == P25_DUID_TSDU) {
		for (uint8_t k = 0; k < P25_TSDU_BLOCKS_MAX && u->nsyms >= p25_block_end_sym(k); ++k) {
			if (p25_block_get(u->air, k, blk) >= 0) block(blk, u);
			else if (candidate.site.invalid != UINT16_MAX) ++candidate.site.invalid;
		}
	} else if (u->duid == P25_DUID_PDU && p25_mbt_status(u, blk)) block(blk, u);
}

bool p25_discovery_begin(const hal_air_t *air, uint32_t start, uint32_t end)
{
	if (status.held || !air || !air->fit || !air->open || !air->close ||
	    !(air->fit(&p25_air_mode.profile) & AIR_FIT_RX) || !start || end < start) return false;
	provider = air;
	memset(&receive_only, 0, sizeof receive_only);
	receive_only.fit = fit_rx;
	receive_only.open = air->open;
	receive_only.close = air->close;
	receive_only.rx_restart = air->rx_restart;
	status = (p25_discovery_status_t){ .start = start, .end = end, .hz = start, .held = true, .scanning = true };
	used = 0;
	return true;
}

bool p25_discovery_open(void)
{
	static const air_session_ops_t ops = {0};
	memset(&candidate, 0, sizeof candidate);
	candidate.site.hz = status.hz;
	__atomic_store_n(&signal, false, __ATOMIC_RELEASE);
	p25_rx_init(&rx, P25_NAC_ANY, unit, NULL, NULL);
	rx.trunk = true;
	return air_session_open(&session, &receive_only, &p25_air_mode, &rx, frame, NULL, P25_UNIT_SYMS_MAX, &ops, NULL);
}

bool p25_discovery_signal(void) { return __atomic_load_n(&signal, __ATOMIC_ACQUIRE); }

void p25_discovery_finish_frequency(int16_t rssi)
{
	air_session_close(&session); // provider callbacks have stopped before reading the candidate
	p25_discovery_site_t *s = &candidate.site;
	if (!s->rssi) s->rssi = rssi;
	for (unsigned k = 0; k < candidate.n; ++k) {
		const p25_discovery_detail_t *d = &candidate.detail[k];
		if (d->kind == P25_TSBK_IDEN && d->u.plan.id == s->channel >> 12 &&
		    d->u.plan.base <= UINT32_MAX / 5u && d->u.plan.spacing && d->u.plan.slots)
			s->advertised_hz = p25_chan_hz(s->channel, d->u.plan.base * 5u,
						      (uint16_t)(d->u.plan.spacing * 25u), d->u.plan.slots);
	}
	if (candidate.net && candidate.rfss && !candidate.conflict) {
		if (candidate.dropped && status.dropped != UINT16_MAX) ++status.dropped;
		unsigned i;
		for (i = 0; i < status.count; ++i)
			if (sites[i].nac == s->nac && sites[i].wacn == s->wacn && sites[i].sysid == s->sysid &&
			    sites[i].rfss == s->rfss && sites[i].site == s->site) break;
		if (i == P25_DISCOVERY_MAX) { if (status.dropped != UINT16_MAX) ++status.dropped; }
		else {
			if (i == status.count) { sites[i] = *s; ++status.count; }
			else if ((s->advertised_hz == s->hz && sites[i].hz != s->hz) ||
				 (sites[i].advertised_hz != sites[i].hz && ((s->rssi && (!sites[i].rssi || s->rssi > sites[i].rssi)) ||
				 (!s->rssi && !sites[i].rssi && s->valid > sites[i].valid)))) sites[i] = *s;
			for (unsigned j = 0; j < candidate.n; ++j) {
				p25_discovery_detail_t d = candidate.detail[j];
				d.owner = (uint8_t)i;
				unsigned k;
				for (k = 0; k < used; ++k)
					if (details[k].owner == i && same_detail(&details[k], &d)) break;
				if (k < P25_DISCOVERY_DETAILS) { details[k] = d; if (k == used) ++used; }
				else if (status.dropped != UINT16_MAX) ++status.dropped;
			}
		}
	} else if (p25_discovery_signal()) ++status.partial;
	++status.checked;
	if (status.end - status.hz < P25_DISCOVERY_STEP) status.scanning = false;
	else status.hz += P25_DISCOVERY_STEP;
}

void p25_discovery_cancel(void) { air_session_close(&session); status.scanning = false; }
void p25_discovery_stop(void) { p25_discovery_cancel(); status.held = false; }
void p25_discovery_fail(void) { status.failed = true; status.scanning = false; air_session_close(&session); }
void p25_discovery_status(p25_discovery_status_t *out) { *out = status; }
bool p25_discovery_result(unsigned index, p25_discovery_site_t *out)
{
	if (index >= status.count) return false;
	*out = sites[index]; return true;
}
bool p25_discovery_detail(unsigned site, unsigned index, p25_discovery_detail_t *out)
{
	for (unsigned i = 0; i < used; ++i)
		if (details[i].owner == site && index-- == 0) { *out = details[i]; return true; }
	return false;
}
#endif
