# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""ambe.py's checks: the FEC against the DMR silence frame and random frames with errors; with the library built,
speech out of mbelib (the silence frame quiet, a frame of voice not)."""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ambe  # noqa: E402

SILENCE = bytes([0xB9, 0xE8, 0x81, 0x52, 0x61, 0x73, 0x00, 0x2A, 0x6B])  # core/dmr/call/dmr_call.c
fails = 0


def check(ok, what):
    global fails
    print(("ok   " if ok else "FAIL ") + what)
    fails += not ok


bits, errs, bad = ambe.fec_decode(SILENCE)
check(errs == 0 and not bad, f"silence frame: no errors ({errs})")
check(ambe.fec_encode(bits) == SILENCE, "silence frame made back")
rng = random.Random(7)
for t in range(300):
    b = [rng.randrange(2) for _ in range(49)]
    f = bytearray(ambe.fec_encode(b))
    # three errors in C0 and three in C1 are corrected; C2, C3 are not protected, so the errors go where the code is
    c = ambe.deinterleave(bytes(f))
    for (cw, n) in ((0, 24), (1, 23)):
        for p in rng.sample(range(n), 3):
            c[cw] ^= 1 << p
    out, e, badc0 = ambe.fec_decode(ambe.interleave(c))
    if out != b or e != 6 or badc0:
        check(False, f"random frame {t}: errors {e}")
        break
else:
    check(True, "300 random frames, 3 + 3 errors corrected")

try:
    v = ambe.Vocoder()
except FileNotFoundError as e:
    print("(no decoder library: " + str(e).split(":")[0] + "; speech not checked)")
    sys.exit(1 if fails else 0)
quiet = max(max(abs(s) for s in v.frame(SILENCE)[0]) for _ in range(10))
v.reset()
# Random parameters: some frames carry a high gain, and those must sound (the loudest of 50)
loud = max(max(abs(s) for s in v.decode([rng.randrange(2) for _ in range(49)])) for _ in range(50))
check(quiet < 1000, f"silence plays quiet (peak {quiet})")
check(loud > 10 * quiet and loud > 1000, f"frames with speech parameters play (loudest peak {loud})")
sys.exit(1 if fails else 0)
