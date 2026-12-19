// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors
// A shim over mbelib (ISC licence, fetched at build time, never committed here) for tools/p25p2/ambe.py: AMBE+2
// 3600x2450 parameter bits, FEC already done, to 160 samples of 8 kHz speech. One decoder state, one caller.
// Build: see README.md beside this file, or the p25p2-mbe workflow.
#include "mbelib.h"

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

static mbe_parms cur, prev, prev_enh;

EXPORT void p2mbe_reset(void)
{
	mbe_initMbeParms(&cur, &prev, &prev_enh);
}

// bits: 49 bytes of 0/1 (C0 data, C1 data, C2, C3, most significant first); errs: bits the FEC corrected (7 or more
// and mbelib repeats the last good frame); uvquality: mbelib's unvoiced quality (3 is its usual)
EXPORT int p2mbe_decode(const char *bits, short *pcm, int errs, int uvquality)
{
	char d[49], es[128];
	float f[160];
	int e = errs, e2 = errs < 0 ? 0 : errs > 64 ? 64 : errs;

	for (int i = 0; i < 49; i++)
		d[i] = (char)(bits[i] & 1);
	mbe_processAmbe2450Dataf(f, &e, &e2, es, d, &cur, &prev, &prev_enh, uvquality);
	mbe_floattoshort(f, pcm);
	return 0;
}
