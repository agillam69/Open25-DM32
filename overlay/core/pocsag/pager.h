// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
#ifndef PAGER_H
#define PAGER_H
#include "pocsag.h"
#include "hal_baseband.h"
#define PAGER_DEFAULT_HZ 148587500u
#define PAGER_DEFAULT_BAUD 512u
#define PAGER_INBOX 10

typedef struct {
	pocsag_page_t page;
	uint16_t id;
	bool unread;
} pager_message_t;

typedef struct {
	pocsag_stats_t stats;
	uint32_t hz, baud, gaps, unread_replaced;
	uint16_t last_id;	// newest stored reception
	uint8_t count, unread;
	bool active, failed;
} pager_status_t;

typedef struct {
	pager_status_t status;
	pager_message_t messages[PAGER_INBOX];
} pager_view_t;

// Owned by the radio task. No RF transmit operation exists in this interface.
bool pager_start(const hal_baseband_t *tap, uint32_t hz, uint32_t baud);
void pager_stop(void);
void pager_fail(void);
bool pager_poll(void); // true when at least one new page has arrived
void pager_delete_all(void); // clear stored pages without resetting reception
void pager_ack(uint16_t id); // 0 acknowledges all stored pages
const pager_view_t *pager_view(void);
#endif
