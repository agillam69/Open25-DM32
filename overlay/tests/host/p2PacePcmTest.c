// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// Copyright (c) 2026 Open25-DM32 Authors
// Open25 (dev40rw): no-mic pacing of the PCM stream; the doubles are hrc7000PcmTest's.
#include <assert.h>
#include <setjmp.h>
#include <stdio.h>
#include <string.h>
#include "modem/hrc7000/hrc7000.h"
#define PLATFORM_HRC7000_H
#define HRC_DMR_GLUE_H
#define CONFIG_VOX 0
#define IRQ_PCM_WR 28
#define IRQ_TIMER6 6
#define TIMER_PCM 6
#define pdFALSE 0
#define pdTRUE 1
#define pdPASS 1
#define portMAX_DELAY 0xffffffffu
#define pdMS_TO_TICKS(x) (x)
#define portYIELD_FROM_ISR(x) ((void)(x))
typedef void *TaskHandle_t;
typedef int BaseType_t;
static void (*handlers[64])(void);
static unsigned now_us, last_sample, fill, gaps, played, writes, irq_off;
static unsigned timer_due, timer_period, task_wakes, room_at;
static unsigned irq_delays, max_irq_pushes, early_pushes, task_pushes;
static bool timer_on, in_irq, started, gated, room_seen;
static jmp_buf task_done;
static unsigned checks, failures;
#define CHECK(c, ...) do { checks++; if (!(c)) { failures++; \
	printf("FAIL PCM: "); printf(__VA_ARGS__); putchar('\n'); } } while (0)

static void consume_to(unsigned t)
{
	assert(t >= now_us);
	now_us = t;
	while (last_sample + 125u <= now_us) {
		last_sample += 125u;
		if (fill) { fill--; played++; }
		else if (started) gaps++;
	}
}
static void timer_event(void)
{
	unsigned before = writes, at = now_us;
	if (timer_period) timer_due += timer_period;
	else timer_on = false;
	in_irq = true;
	assert(handlers[IRQ_TIMER6] != NULL);
	handlers[IRQ_TIMER6]();
	in_irq = false;
	unsigned pushed = writes - before;
	if (pushed > max_irq_pushes) max_irq_pushes = pushed;
	if (now_us != at) irq_delays++;
}
static void advance(unsigned t)
{
	while (timer_on && timer_due <= t) {
		if (timer_due > now_us) consume_to(timer_due);
		timer_event();
	}
	if (now_us < t) consume_to(t);
}
static uint32_t fake_rd(hrc7000_t *m, uint32_t off)
{
	(void)m; (void)off;
	if (fill > C7_PROMPT_CHUNK) { room_seen = false; return C7_AUDIO_RING_FULL; }
	if (!room_seen) { room_seen = true; room_at = now_us; }
	return 0;
}
static bool fake_push(hrc7000_t *m, const int16_t *p)
{
	(void)m;
	assert(!gated);
	if (fill > C7_PROMPT_CHUNK) { room_seen = false; return false; }
	if (!room_seen || now_us - room_at < 200u) early_pushes++;
	if (!in_irq) task_pushes++;
	assert(p[0] != 0);
	fill += C7_PROMPT_CHUNK;
	writes++;
	started = true;
	room_seen = false;
	return true;
}
#define hrc7000_rd fake_rd
#define hrc7000_prompt_push fake_push
static uint32_t hrc_irq_save(void) { unsigned s = irq_off; irq_off = 1; return s; }
static void hrc_irq_restore(uint32_t s) { irq_off = s; }
static void hrc_irq_register(uint8_t n, void (*f)(void)) { handlers[n] = f; }
static void hrc_irq_enable(uint8_t n, bool on) { (void)n; (void)on; }
static void hrc_timer_ack(uint8_t n) { assert(n == TIMER_PCM); }
static void hrc_timer_periodic(uint8_t n, uint32_t us)
{ assert(n == TIMER_PCM && us == 2000); timer_period = us; timer_due = now_us + us; timer_on = true; }
static void hrc_timer_oneshot(uint8_t n, uint32_t us)
{ assert(n == TIMER_PCM && us > 0); timer_period = 0; timer_due = now_us + us; timer_on = true; }
static void hrc_timer_stop(uint8_t n) { assert(n == TIMER_PCM); timer_on = false; }
static uint32_t hrc_micros(void) { return now_us; }
static void hrc_barrier(void) { }
void hal_delay_us(uint32_t us) { if (in_irq) irq_delays++; consume_to(now_us + us); }
static bool hrc_dmr_tx_active(void) { return gated; }
static unsigned ulTaskNotifyTake(int clear, unsigned timeout)
{ (void)clear; (void)timeout; if (task_wakes++) longjmp(task_done, 1); return 1; }
static void xTaskNotifyGive(TaskHandle_t t) { (void)t; }
static void vTaskNotifyGiveFromISR(TaskHandle_t t, BaseType_t *w) { (void)t; *w = 0; }
static int xTaskCreate(void (*f)(void *), const char *n, unsigned z, void *a, unsigned p, TaskHandle_t *h)
{ (void)f; (void)n; (void)z; (void)a; (void)p; *h = (void *)1; return pdPASS; }
void hrc7000_set_crit(hrc7000_t *m, uint32_t (*s)(void), void (*r)(uint32_t))
{ (void)m; (void)s; (void)r; }
void hrc7000_audio_bits(hrc7000_t *m, uint32_t set, uint32_t clear)
{ m->audio_ctl = (m->audio_ctl | set) & ~clear; }
#ifndef AUDIO_PCM_SOURCE
#define AUDIO_PCM_SOURCE "../../platform/hrc7000/audio_pcm.c"
#endif
#include AUDIO_PCM_SOURCE

static unsigned decode_us, action;
static int16_t value;

// Open25 (dev40rw): the stream without the mic PCM (hrc_audio_pcm_no_mic), for Phase 2 voice: the mic bit stops the
// modem's receive copy. The doubles above are hrc7000PcmTest's
static hrc7000_t *dev;
static unsigned blocks_made;
static void decode(const int16_t *in, int16_t *out, void *ctx)
{
	(void)ctx;
	for (unsigned i = 0; i < AUDIO_BLOCK_SAMPLES; i++) {
		if (no_mic) CHECK(in[i] == 0, "a paced block reads a silent mic");
		out[i] = value;
	}
	blocks_made++;
	(void)decode_us; (void)action;
}
// The audio task runs once for a waiting block
static void service(void)
{
	if (mic_ready < 0) return;
	task_wakes = 0;
	if (!setjmp(task_done)) audio_task(NULL);
}
static void run_for(unsigned us)
{
	unsigned end = now_us + us;
	while (now_us < end) {
		advance(now_us + 500u < end ? now_us + 500u : end);
		service();
	}
}
static bool mic_bit(void) { return (dev->audio_ctl & C7_AUDIO_PCM_MIC) != 0; }

static void fresh(void)
{
	hrc_audio_pcm_stop();
	hrc_audio_pcm_speaker(false);
	hrc_audio_pcm_hold(false);
	hrc_audio_pcm_no_mic(false);
	now_us = last_sample = fill = gaps = played = writes = irq_off = 0;
	timer_on = in_irq = started = gated = room_seen = false;
	tx_gated = false;
	value = 1000;
	blocks_made = 0;
	mic_ready = -1;
	dev->audio_ctl = 0;
}

static void test_unrouted(void)
{
	fresh();
	hrc_audio_pcm_no_mic(true);
	CHECK(hrc_audio_pcm_start(decode, NULL), "stream starts without the mic");
	CHECK(!mic_bit(), "no mic PCM bit at start (%x)", (unsigned)dev->audio_ctl);
	run_for(400000u);
	CHECK(blocks_made >= 19 && blocks_made <= 21, "unrouted: a block every 20 ms by time (%u in 400 ms)", blocks_made);
	CHECK(!mic_bit(), "mic PCM bit stays off");
}

static void test_routed(void)
{
	fresh();
	hrc_audio_pcm_no_mic(true);
	hrc_audio_pcm_start(decode, NULL);
	hrc_audio_pcm_speaker(true);
	run_for(100000u);
	unsigned g0 = gaps, b0 = blocks_made, p0 = played;
	run_for(1000000u);
	unsigned made = blocks_made - b0, play = played - p0;
	CHECK(gaps == g0, "routed: no gaps once playing (%u missing samples)", gaps - g0);
	CHECK(play >= 7900 && play <= 8100, "routed: plays at 8 kHz (%u samples in 1 s)", play);
	CHECK(made >= 49 && made <= 51, "routed: blocks at the FIFO's rate (%u in 1 s)", made);
	CHECK(!mic_bit(), "mic PCM bit stays off while routed");
	uint8_t depth = (uint8_t)((spk_head + SPK_BLOCKS - spk_tail) % SPK_BLOCKS);
	CHECK(depth >= 1 && depth <= PACE_DEPTH, "queue held near PACE_DEPTH (%u)", depth);
}

static void test_switch(void)
{
	fresh();
	CHECK(hrc_audio_pcm_start(decode, NULL), "stream starts with the mic");
	CHECK(mic_bit(), "mic PCM bit set by a normal start");
	hrc_audio_pcm_no_mic(true);
	CHECK(!mic_bit(), "no_mic clears the mic bit while running");
	run_for(100000u);
	CHECK(blocks_made >= 4, "paced blocks come after the switch (%u)", blocks_made);
	hrc_audio_pcm_no_mic(false);
	CHECK(mic_bit(), "the mic bit back when no_mic ends while running");
	unsigned b = blocks_made;
	run_for(100000u);
	CHECK(blocks_made == b, "no paced blocks without no_mic (the mic paces; none in the doubles) (%u)", blocks_made - b);
	hrc_audio_pcm_stop();
	CHECK(!mic_bit(), "stop clears the mic bit");
	hrc_audio_pcm_no_mic(true);
	hrc_audio_pcm_start(decode, NULL);
	hrc_audio_pcm_stop();
	hrc_audio_pcm_no_mic(false);
	CHECK(!mic_bit(), "no_mic ending with the stream stopped leaves the mic off");
}

int main(void)
{
	(void)hrc_timer_ack; (void)hrc_timer_periodic; (void)hrc_timer_oneshot; (void)hrc_timer_stop;
	(void)hal_delay_us; (void)max_irq_pushes; (void)early_pushes; (void)task_pushes; (void)irq_delays;
	(void)xTaskNotifyGive;
	static uint32_t regs[0x1000 / 4];
	static hrc7000_t m;
	m.regs = regs;
	dev = &m;
	hrc_audio_pcm_attach(&m, NULL);
	test_unrouted();
	test_routed();
	test_switch();
	hrc_audio_pcm_stop();
	printf("p2PacePcmTest: %u checks, %u failures\n", checks, failures);
	return failures != 0;
}
