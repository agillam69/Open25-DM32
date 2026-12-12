// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors

#ifndef SYSTEM_STATS_H
#define SYSTEM_STATS_H

#include <stddef.h>

void system_stats_tick(void);
// The allocator calls these with its lock held, using the full block size.
void system_stats_alloc(size_t bytes);
void system_stats_free(size_t bytes);

#endif
