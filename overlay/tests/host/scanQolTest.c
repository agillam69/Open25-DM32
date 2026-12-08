// SPDX-License-Identifier: MIT
// Open25: the scan engine's quality-of-use additions (core/radio/scan.c): the birdie skip and the activity log.
//
//   make -C tests/host scanQolTest && (cd tests/host && ./scanQolTest)
#include <stdio.h>
#include <string.h>
#include "radio/scan.h"

static int failures, checks;
#define CHECK(cond, ...) do { checks++; if (!(cond)) { failures++; printf("FAIL %s:%d: ", __FILE__, __LINE__); \
	printf(__VA_ARGS__); printf("\n"); } } while (0)

static bool all_usable(uint16_t pos, void *ctx) { (void)pos; (void)ctx; return true; }

static uint32_t T;

// One stop: tuned at T, polled every 10 ms for ms with the given signal; returns the action that ended it (or NONE)
static scan_act_t stop(scan_t *s, uint32_t ms, bool active, bool carrier, bool sync)
{
	scan_tuned(s, T);
	for (uint32_t t = 0; t <= ms; t += 10) {
		T += 10;
		scan_act_t a = scan_poll(s, T, active, carrier, sync);
		if (a != SCAN_ACT_NONE) {
			return a;
		}
	}
	return SCAN_ACT_NONE;
}

static scan_cfg_t cfg(bool birdie)
{
	scan_cfg_t c = { .dwell_ms = 150, .probe_ms = 300, .hold_ms = 0, .delay_ms = 500,
			 .resume = SCAN_RESUME_CARRIER, .priority = false, .birdie = birdie };
	return c;
}

static void test_birdie(void)
{
	T = 1000;
	scan_t s;
	memset(&s, 0, sizeof s);
	s.origin_pos = 0;
	scan_cfg_t c = cfg(true);
	scan_begin(&s, SCAN_ZONE, &c, T);
	// Positions 0..3; position 2 has a steady bare carrier
	int seen2 = 0;
	for (int sweep = 0; sweep < 6; sweep++) {
		for (int k = 0; k < 4; k++) {
			int p = scan_next_pos(&s, 4, all_usable, NULL);
			CHECK(p >= 0, "a stop");
			if (p == 2) {
				seen2++;
				CHECK(stop(&s, 2000, false, true, false) == SCAN_ACT_NEXT, "probe runs out");
			} else {
				CHECK(stop(&s, 2000, false, false, false) == SCAN_ACT_NEXT, "quiet stop");
			}
		}
	}
	CHECK(seen2 == SCAN_BIRDIE_PROBES, "birdie visited %d times, then left out", seen2);
	CHECK(scan_birdie_skipped(2, T) && scan_birdies_now(T) == 1 && scan_birdie_total() == 1, "skipped");
	// It comes back after SCAN_BIRDIE_SKIP_MS
	T += SCAN_BIRDIE_SKIP_MS + 10;
	CHECK(!scan_birdie_skipped(2, T) && scan_birdies_now(T) == 0, "back after the skip time");

	// Sync heard (a DMR channel with other traffic) is not a birdie; neither is a carrier that holds
	c = cfg(true);
	scan_begin(&s, SCAN_ZONE, &c, T);
	for (int i = 0; i < 6; i++) {
		CHECK(scan_next_pos(&s, 1, all_usable, NULL) == 0, "the only stop");
		stop(&s, 2000, false, true, true);
	}
	CHECK(!scan_birdie_skipped(0, T), "sync is not a birdie");
	// Birdie off (trunked stops, VFO): never skipped
	c = cfg(false);
	scan_begin(&s, SCAN_ZONE, &c, T);
	for (int i = 0; i < 6; i++) {
		scan_next_pos(&s, 2, all_usable, NULL);
		stop(&s, 2000, false, true, false);
	}
	CHECK(scan_birdies_now(T) == 0, "birdie off");
	// Two bare probe-outs then a call: the count starts again
	c = cfg(true);
	scan_begin(&s, SCAN_ZONE, &c, T);
	for (int i = 0; i < 2; i++) {
		CHECK(scan_next_pos(&s, 1, all_usable, NULL) == 0, "stop 0");
		stop(&s, 2000, false, true, false);
	}
	scan_next_pos(&s, 1, all_usable, NULL);
	stop(&s, 400, true, true, false);	// a call holds
	stop(&s, 2000, false, false, false);
	for (int i = 0; i < 2; i++) {
		scan_next_pos(&s, 1, all_usable, NULL);
		stop(&s, 2000, false, true, false);
	}
	CHECK(!scan_birdie_skipped(0, T), "a call cleared the count");
	// Every stop a birdie: they are scanned anyway, the scan never ends for it
	for (int i = 0; i < 3; i++) {
		scan_next_pos(&s, 1, all_usable, NULL);
		stop(&s, 2000, false, true, false);
	}
	CHECK(scan_birdie_skipped(0, T) && scan_next_pos(&s, 1, all_usable, NULL) == 0, "only birdies: still scanned");
	// A copy of the scan (the radio core's look-ahead) moves nothing of the real one
	scan_t copy = s;
	scan_next_pos(&copy, 1, all_usable, NULL);
	CHECK(s.cur_pos == 0, "copy left the scan alone");
}

static void test_activity(void)
{
	scan_activity_clear();
	T = 50000;
	scan_t s;
	memset(&s, 0, sizeof s);
	scan_cfg_t c = cfg(false);
	scan_begin(&s, SCAN_ZONE, &c, T);
	scan_next_pos(&s, 3, all_usable, NULL);
	scan_tuned(&s, T);
	T += 100;
	CHECK(scan_poll(&s, T, true, true, false) == SCAN_ACT_NONE && s.phase == SCAN_PH_HOLD, "holds");
	scan_activity_hit(78, "SES EAST/CENT", T);
	T += 4000;
	scan_poll(&s, T, false, false, false);		// the call ends after 4 s
	uint8_t n;
	const scan_act_t_entry *a = scan_activity(&n);
	CHECK(n == 1 && a[0].ch == 78 && a[0].hits == 1 && a[0].total_ms == 4000 && strcmp(a[0].name, "SES EAST/CENT") == 0,
	      "logged: n %u ch %u hits %u total %u", n, a[0].ch, a[0].hits, (unsigned)a[0].total_ms);
	scan_activity_hit(74, "FRV DISPATCH", T + 10);
	scan_activity_hit(78, "SES EAST/CENT", T + 20);
	a = scan_activity(&n);
	CHECK(n == 2 && a[0].ch == 78 && a[0].hits == 2 && a[1].ch == 74, "most recent first, counted");
	// Full: the least recently heard gives way; a long name is cut to the codeplug's length
	for (uint16_t ch = 100; ch < 100 + SCAN_ACT_MAX; ch++) {
		scan_activity_hit(ch, "A NAME LONGER THAN SIXTEEN", T + ch);
	}
	a = scan_activity(&n);
	CHECK(n == SCAN_ACT_MAX && a[0].ch == 100 + SCAN_ACT_MAX - 1 && strlen(a[0].name) == CODEPLUG_NAME_LEN, "full");
	bool has74 = false;
	for (uint8_t i = 0; i < n; i++) {
		has74 |= a[i].ch == 74 || a[i].ch == 78;
	}
	CHECK(!has74, "oldest dropped");
	scan_activity_clear();
	scan_activity(&n);
	CHECK(n == 0, "cleared");
}

int main(void)
{
	test_birdie();
	test_activity();
	printf("scanQolTest: %d checks, %d failures\n", checks, failures);
	return failures != 0;
}
