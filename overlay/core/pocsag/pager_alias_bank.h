// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
#ifndef PAGER_ALIAS_BANK_H
#define PAGER_ALIAS_BANK_H
#include "pager_alias.h"
#define PAGER_BANK_COUNT 2000u
#define PAGER_BANK_SIZE 0x12000u
#define PAGER_BANK_HEADER 16u
#define PAGER_BANK_RECORD 35u
typedef struct { uint32_t addr, generation; uint16_t count; } pager_alias_bank_t;
typedef bool (*pager_alias_read_t)(uint32_t, void *, uint32_t);
typedef uint32_t (*pager_alias_crc_t)(uint32_t, const void *, uint32_t);
static inline uint32_t pager_bank_u32(const uint8_t *b)
{
	return (uint32_t)b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 | (uint32_t)b[3] << 24;
}
static inline uint32_t pager_bank_ric(const uint8_t *b)
{
	return (uint32_t)b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16;
}
static inline bool pager_bank_valid_record(const uint8_t *b)
{
	unsigned n = b[3] + b[4];
	if (pager_bank_ric(b) > 0x1fffffu || !n || n > PAGER_ALIAS_TEXT) return false;
	for (unsigned i = 0; i < n; ++i)
		if (b[5+i] < 32 || b[5+i] > 126) return false;
	for (unsigned i = n; i < PAGER_ALIAS_TEXT; ++i)
		if (b[5+i] != 0) return false;
	return true;
}
static inline bool pager_bank_open(pager_alias_read_t read, pager_alias_crc_t crc, uint32_t addr, pager_alias_bank_t *out)
{
	uint8_t h[PAGER_BANK_HEADER], buf[4 * PAGER_BANK_RECORD];
	if (!read(addr, h, sizeof h) || memcmp(h, "PGA2", 4)) return false;
	uint32_t generation = pager_bank_u32(h + 4), sum = crc(0, h, 12), prev = 0;
	unsigned count = h[8] | (unsigned)h[9] << 8;
	if (!generation || count > PAGER_BANK_COUNT || h[10] != PAGER_BANK_RECORD || h[11]) return false;
	for (unsigned i = 0; i < count;) {
		unsigned n = count - i < 4 ? count - i : 4;
		if (!read(addr + PAGER_BANK_HEADER + i * PAGER_BANK_RECORD, buf, n * PAGER_BANK_RECORD)) return false;
		sum = crc(sum, buf, n * PAGER_BANK_RECORD);
		for (unsigned j = 0; j < n; ++j, ++i) {
			const uint8_t *r = buf + j * PAGER_BANK_RECORD;
			uint32_t ric = pager_bank_ric(r);
			if (!pager_bank_valid_record(r) || (i && ric <= prev)) return false;
			prev = ric;
		}
	}
	if (sum != pager_bank_u32(h + 12)) return false;
	*out = (pager_alias_bank_t){ addr, generation, (uint16_t)count };
	return true;
}
static inline bool pager_bank_lookup(pager_alias_read_t read, const pager_alias_bank_t *bank, uint32_t ric, char out[PAGER_ALIAS_LABEL])
{
	unsigned lo = 0, hi = bank->count;
	uint8_t r[PAGER_BANK_RECORD];
	out[0] = 0;
	while (lo < hi) {
		unsigned mid = lo + (hi - lo) / 2;
		if (!read(bank->addr + PAGER_BANK_HEADER + mid * PAGER_BANK_RECORD, r, sizeof r) || !pager_bank_valid_record(r)) return false;
		uint32_t id = pager_bank_ric(r);
		if (id < ric) lo = mid + 1;
		else if (id > ric) hi = mid;
		else {
			unsigned a = r[3], b = r[4], pos = a;
			memcpy(out, r + 5, a);
			if (a && b) { memcpy(out + pos, " / ", 3); pos += 3; }
			memcpy(out + pos, r + 5 + a, b);
			out[pos + b] = 0;
			return true;
		}
	}
	return false;
}
#endif
