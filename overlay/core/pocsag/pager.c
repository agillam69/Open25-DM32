// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
#include "pager.h"
#include <string.h>

static pager_view_t view = { .status = { .hz = PAGER_DEFAULT_HZ, .baud = PAGER_DEFAULT_BAUD } };
static pocsag_t decoder;
static const hal_baseband_t *source;
static uint16_t next_id;
static uint32_t expected_us;
static bool timed, arrived;

static void ready(void *ctx, const pocsag_page_t *page)
{
	(void)ctx;
	// Keep the newest ten receptions, even if the oldest page is still unread.
	unsigned index = view.status.count;
	if (index == PAGER_INBOX) {
		if (view.messages[0].unread) {
			--view.status.unread;
			++view.status.unread_replaced;
		}
		for (unsigned i = 0; i + 1 < view.status.count; ++i)
			view.messages[i] = view.messages[i + 1];
		index = view.status.count - 1;
	} else {
		++view.status.count;
	}
	// The screen holds a 16-bit identifier. Skip zero and any still-held ID on wrap.
	bool collision;
	do {
		if (++next_id == 0) ++next_id;
		collision = false;
		for (unsigned i = 0; i < view.status.count; ++i)
			if (view.messages[i].id == next_id) collision = true;
	} while (collision);
	view.messages[index] = (pager_message_t){ .page = *page, .id = next_id, .unread = true };
	view.status.last_id = next_id;
	++view.status.unread;
	arrived = true;
}

bool pager_start(const hal_baseband_t *tap, uint32_t hz, uint32_t baud)
{
	if (view.status.active || !tap || !tap->rx_start || !tap->rx_read || !tap->rx_stop || tap->rx_channels != 1 ||
	    !pocsag_init(&decoder, tap->rx_rate_hz, baud, ready, NULL) || !tap->rx_start()) {
		view.status.failed = true;
		return false;
	}
	source = tap;
	view.status.active = true;
	view.status.failed = false;
	view.status.hz = hz;
	view.status.baud = baud;
	view.status.stats = decoder.stats;
	view.status.gaps = 0;
	timed = false;
	return true;
}

void pager_stop(void)
{
	if (view.status.active) {
		source->rx_stop();
		pocsag_gap(&decoder);
		view.status.stats = decoder.stats;
		view.status.active = false;
	}
}
void pager_fail(void) { view.status.failed = true; }

bool pager_poll(void)
{
	if (!view.status.active)
		return false;
	arrived = false;
	// Bound work per tick while draining more than one receive half if necessary.
	int16_t buf[64];
	for (unsigned chunk = 0; chunk < 8; ++chunk) {
		uint32_t start = source->rx_time_us ? source->rx_time_us() : 0;
		uint16_t n = source->rx_read(buf, sizeof buf / sizeof buf[0]);
		if (!n)
			break;
		if (source->rx_time_us) {
			int32_t delta = (int32_t)(start - expected_us);
			if (timed && (delta > 2000 || delta < -2000)) {
				++view.status.gaps;
				pocsag_gap(&decoder);
			}
			expected_us = start + (uint32_t)n * 1000000u / source->rx_rate_hz;
			timed = true;
		}
		for (unsigned i = 0; i < n; ++i)
			pocsag_sample(&decoder, buf[i]);
	}
	view.status.stats = decoder.stats;
	return arrived;
}

void pager_delete_all(void)
{
	memset(view.messages, 0, sizeof view.messages);
	view.status.count = 0;
	view.status.unread = 0;
}

void pager_ack(uint16_t id)
{
	for (unsigned i = 0; i < view.status.count; ++i)
		if ((id == 0 || view.messages[i].id == id) && view.messages[i].unread) {
			view.messages[i].unread = false;
			--view.status.unread;
		}
}
const pager_view_t *pager_view(void) { return &view; }
