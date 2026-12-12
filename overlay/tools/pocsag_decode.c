// SPDX-License-Identifier: MIT
// Copyright (c) 2026 The RadioFoundry Authors
// Offline receive-only diagnostic for the existing debug link's raw sample tap.
#include "pocsag/pocsag.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <inttypes.h>

static void ready(void *ctx, const pocsag_page_t *page)
{
	(void)ctx;
	printf("RIC=%07" PRIu32 " function=%u truncated=%u text=%s\n", page->ric, page->function,
	       page->truncated, page->text);
}

int main(int argc, char **argv)
{
	if (argc != 4 || (strcmp(argv[2], "8") && strcmp(argv[2], "16"))) {
		fprintf(stderr, "usage: %s BAUD 8|16 FILE.raw (8000 Hz signed PCM, 16-bit little endian)\n", argv[0]);
		return 2;
	}
	pocsag_t p;
	char *end;
	unsigned long baud = strtoul(argv[1], &end, 10);
	if (*end || baud > 2400 || !pocsag_init(&p, 8000, (uint32_t)baud, ready, NULL)) {
		fprintf(stderr, "baud must be 512, 1200 or 2400\n");
		return 2;
	}
	FILE *f = fopen(argv[3], "rb");
	if (!f) {
		perror(argv[3]);
		return 2;
	}
	bool wide = !strcmp(argv[2], "16");
	int lo;
	int status = 0;
	while ((lo = fgetc(f)) != EOF) {
		int32_t sample;
		if (wide) {
			int hi = fgetc(f);
			if (hi == EOF) {
				fprintf(stderr, "truncated sample\n");
				status = 2;
				break;
			}
			sample = lo | (hi << 8);
			if (sample >= 32768)
				sample -= 65536;
		} else {
			sample = (lo >= 128 ? lo - 256 : lo) * 256;
		}
		pocsag_sample(&p, (int16_t)sample);
	}
	if (ferror(f)) {
		perror(argv[3]);
		status = 2;
	}
	fclose(f);
	const pocsag_stats_t *s = &p.stats;
	printf("samples=%" PRIu32 " bits=%" PRIu32 " software_syncs=%" PRIu32 " valid=%" PRIu32
	       " corrected=%" PRIu32 " invalid=%" PRIu32 " losses=%" PRIu32 " pages=%" PRIu32
	       " rejected=%" PRIu32 " locked=%u inverted=%u hardware_sync=unavailable\n", s->samples, s->bits, s->syncs, s->valid,
	       s->corrected, s->invalid, s->losses, s->pages, s->rejected, s->locked, s->inverted);
	return status ? status : s->pages ? 0 : 1;
}
