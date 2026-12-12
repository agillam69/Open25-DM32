// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
#ifndef RFOUNDRY_P25_DISCOVERY_H
#define RFOUNDRY_P25_DISCOVERY_H
#include "p25_tsbk.h"
#include "hal_air.h"

#define P25_DISCOVERY_START 400000000u
#define P25_DISCOVERY_END 430000000u
#define P25_DISCOVERY_STEP 6250u
#define P25_DISCOVERY_MAX 64u
#define P25_DISCOVERY_DETAILS 128u

typedef struct {
	uint32_t hz, wacn, advertised_hz;
	uint16_t nac, sysid, channel;
	uint8_t rfss, site, lra, ssc;
	int16_t rssi;
	uint16_t valid, invalid;
} p25_discovery_site_t;

typedef struct {
	uint8_t owner, kind; // IDEN, ADJ, SCCB
	union {
		p25_iden_air_t plan;
		struct { uint16_t sysid, ch; uint8_t rfss, site, lra, ssc; } neighbor;
		struct { uint16_t ch[2]; uint8_t rfss, site; } secondary;
	} u;
} p25_discovery_detail_t;

typedef struct {
	uint32_t start, end, hz, checked;
	uint16_t partial, dropped;
	uint8_t count;
	bool held, scanning, failed;
} p25_discovery_status_t;

// Radio task owns these operations. Provider callbacks only modify the private candidate.
bool p25_discovery_begin(const hal_air_t *air, uint32_t start, uint32_t end);
bool p25_discovery_open(void);
bool p25_discovery_signal(void);
void p25_discovery_finish_frequency(int16_t rssi);
void p25_discovery_cancel(void);
void p25_discovery_stop(void);
void p25_discovery_fail(void);
void p25_discovery_status(p25_discovery_status_t *out);
bool p25_discovery_result(unsigned index, p25_discovery_site_t *out);
bool p25_discovery_detail(unsigned site, unsigned index, p25_discovery_detail_t *out);
#endif
