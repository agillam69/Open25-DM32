// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors

#include "config.h"
#if CONFIG_SYSTEM_STATS
#include "app/system_stats.h"
#include "app/task_stack.h"
#include "board.h"
#include "ui/fmt.h"
#include "storage/storage.h"
#if CONFIG_CRASH_LOG
#include "crash/crash.h"
#endif
#if CONFIG_DMR
#include "codeplug/dmr_iddb.h"
#include "dmr/ambe/ambeVoice.h"
#endif
#include "ui/ui_svc.h"
#include "FreeRTOS.h"
#include "task.h"

static volatile uint8_t cpu_busy = UI_SYSTEM_CPU_PENDING;
static unsigned ticks, busy_ticks;
static volatile uint32_t uptime_s;
static size_t heap_used;

void system_stats_tick(void)
{
	if (xTaskGetCurrentTaskHandle() != xTaskGetIdleTaskHandle())
		busy_ticks++;
	if (++ticks == configTICK_RATE_HZ) {
		cpu_busy = (uint8_t)((100u * busy_ticks + ticks / 2u) / ticks);
		uptime_s++;
		ticks = busy_ticks = 0;
	}
}

void system_stats_alloc(size_t bytes) { heap_used += bytes; }
void system_stats_free(size_t bytes) { heap_used -= bytes; }

void ui_svc_system_stats(ui_system_stats_t *out)
{
	out->cpu_busy = cpu_busy;
	out->uptime_s = uptime_s;
#if CONFIG_CRASH_LOG
	out->reset_cause = crash_reset()->cause;
#else
	out->reset_cause = 0;
#endif
	// Both heap implementations update their byte counts under the scheduler lock.
	vTaskSuspendAll();
	out->heap_used = (uint32_t)heap_used;
	out->heap_total = out->heap_used + (uint32_t)xPortGetFreeHeapSize();
	(void)xTaskResumeAll();

	out->channels_total = 0;
	out->channels_used = 0;
	if (codeplug_source() == CODEPLUG_OPENFW) {
		out->channels_total = CODEPLUG_CHANNELS_MAX;
		uint16_t last = codeplug_channel_count();
		for (uint16_t n = 1; n <= last; n++)
			out->channels_used += codeplug_channel_used(n);
	}
}

static ui_system_details_t details;

#if CONFIG_DMR
static bool count_contact(uint16_t index, const contact_t *contact, void *ctx)
{
	(void)index;
	uint16_t *count = ctx;
	if (contact != NULL)
		++*count;
	return true;
}
#endif

static void sample_details(void *ctx)
{
	(void)ctx;
	static task_stack_t stacks[TASK_STACK_MAX];
	ui_system_details_t sample = { .ready = true };
	HeapStats_t heap;
	vPortGetHeapStats(&heap);
	sample.heap_free = (uint32_t)heap.xAvailableHeapSpaceInBytes;
	sample.heap_min_free = (uint32_t)heap.xMinimumEverFreeBytesRemaining;
	sample.heap_largest = (uint32_t)heap.xSizeOfLargestFreeBlockInBytes;

	unsigned count = task_stack_snapshot(stacks, TASK_STACK_MAX, NULL);
	if (count) {
		unsigned least = 0;
		for (unsigned n = 1; n < count; n++)
			if (stacks[n].free_bytes < stacks[least].free_bytes)
				least = n;
		sample.stack_free = stacks[least].free_bytes;
		str_copy(sample.stack_task, sizeof sample.stack_task, stacks[least].name);
	}

	if (codeplug_source() == CODEPLUG_OPENFW) {
		sample.zones_total = CODEPLUG_ZONES_MAX;
		sample.zones_used = codeplug_zones_stored() ? codeplug_zone_count() : 0;
#if CONFIG_DMR
		if (codeplug_contacts_each(count_contact, &sample.contacts_used))
			sample.contacts_total = CODEPLUG_CONTACTS_MAX;
#endif
	}
#if CONFIG_DMR
	sample.iddb_records = dmr_iddb_count();
	dmr_iddb_space(&sample.iddb_used, &sample.iddb_total);
	if (board.dmr != NULL) {
		ambe_voice_stats_t voice;
		ambeVoiceGetStats(&voice);
		sample.rx_underruns = voice.rx_underruns;
		sample.voice_available = true;
		if (board.dmr->health != NULL) {
			dmr_modem_health_t health;
			board.dmr->health(&health);
			sample.modem_stalls = health.stalls;
			sample.modem_stuck = health.stuck;
			sample.modem_available = true;
		}
	}
#endif
	taskENTER_CRITICAL();
	details = sample;
	taskEXIT_CRITICAL();
}

bool ui_svc_system_details_request(void)
{
	taskENTER_CRITICAL();
	details.ready = false;
	taskEXIT_CRITICAL();
	return storage_job_post(sample_details, NULL);
}

void ui_svc_system_details(ui_system_details_t *out)
{
	taskENTER_CRITICAL();
	*out = details;
	taskEXIT_CRITICAL();
}
#endif
