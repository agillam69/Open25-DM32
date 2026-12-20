<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# P25 Phase 2 receive on the DM-32UV: design note

Receive only. Nothing here transmits, and the Phase 2 path has no transmit code.

## 1. What the radio can demodulate

The DM-32UV has no Phase 2 hardware. The HR_C7000's own receiver is fixed at 4800-baud 4FSK. P25 Phase 1 already
uses the only other path: the **FM receive copy** (upstream `modem-hrc7000.md` 10.1). That copy is the discriminator
output written to RX RAM at **8000 samples/s** (fixed: one 256-sample half every 32.0 ms, measured), with a low-pass
upstream reports as about 3 kHz (not measured). `hrc_baseband` exposes it as a sample tap (`hal_baseband_t`, a
512-sample ring = 64 ms).

The Phase 2 outbound is H-DQPSK at 6000 symbols/s. An FM discriminator turns a pi/4-DQPSK symbol's phase change
(+-pi/4, +-3pi/4) into its integral over one symbol, so the tap carries the same 4-level signal a C4FM receiver sees
(dibit 01 = +3, 00 = +1, 10 = -1, 11 = -3). The difficulty is the rate: 8000 / 6000 = 1.33 samples per symbol, and
the 3 kHz low-pass cuts below the signal's 3.6 kHz edge. The existing soft modem (`air_softmodem.c`) refuses any
rate under 5/3 of the symbol rate, so Phase 2 needs its own demodulator.

Simulation and a real capture both say it works with an **adaptive equalizer**:

| Input | No equalizer, SER | Equalized (9 T/2 taps, LMS), SER |
|---|---|---|
| Simulated H-DQPSK, ideal 48 kHz discriminator, 30 dB | 0.34 % | (reference) |
| Simulated, 8 kHz tap, 3 kHz 4th-order low-pass, 30 dB / 20 dB | fails (75 %) | 0.29 % / 0.94 % |
| Real Phase 2 capture (SigIDWiki "P25 Phase 2 TDMA CC", 96 kHz discriminator audio), tap emulated: 3 kHz low-pass, 8 kHz, no added noise | 0.9 % | **0.000 %** (30,420 symbols) |
| Same, 20 dB / 15 dB / 12 dB added noise | 1.8 / 4.9 / 9.3 % | 0.02 / 1.4 / 6.1 % |
| Same, 2.6 kHz low-pass, 15 dB | 15.8 % | 1.8 % |

The real-capture reference bits are confirmed by the codes, not assumed: all 87 LCCH bursts pass RS(63,35) and CRC-16,
and all 24 scrambled FACCH/SACCH bursts pass RS and CRC-12 once descrambled with the system's own WACN / system ID /
color code read from its LCCH. The equalized 8 kHz demodulator passes 85 of 85 LCCH bursts.

The firmware's receiver itself (`p25p2_rx.c`, run as an exact integer mirror, `tools/p25p2`) on that recording through
the emulated tap: one lock, no loss, the superframe place known for 172 of 174 slots, and every LCCH (87/87) and every
scrambled FACCH/SACCH (86/86) passing its RS code and CRC, clean, at 20 dB, at 20 dB with +30 ppm of clock offset and
at 15 dB with -50 ppm.

The host test's synthetic channel (an ideal H-DQPSK modulator into a discriminator) has an error floor of about one
symbol in 300 whatever the noise: a 3pi/4 step passing near zero amplitude slips the discriminator. The recording shows
no such floor; whether the real transmitter and the radio's IF filter avoid it on RMR is for the on-air test.

Not covered by that capture: simulcast (Phase 2 through a discriminator degrades badly under simulcast delay spread,
as it does for every discriminator decoder), fading, and the real chip's filter shape and sample clock. Those are
what the on-air test on RMR site 57 answers.

## 2. Receiver structure

```
tap 8 kHz ─► x3 polyphase interpolator (24 kHz) ─► one-symbol integrate & dump ─► S-ISCH correlator (timing, level)
          ─► T/2 equalizer (9 taps + offset), trained on every S-ISCH, decision directed between ─► dibits
          ─► slot framer (180 dibits; ISCH at 0-19) ─► superframe position from I-ISCH / S-ISCH pattern
          ─► our logical channel's slots ─► descramble ─► DUID ─► 4V / 2V voice, FACCH / SACCH MAC
```

* **Timing.** Symbols are sampled between the 24 kHz line's samples (linear interpolation: the line is eight times
  the signal's band) at a phase in 1/256 of a sample. Each S-ISCH (two in every four slots) measures its correlation
  peak to a fraction of a sample on the raw line, and a damped proportional-integral loop (1/4 and 1/32 a sync) moves
  the phase. The integral learns the clock difference between radio and site, so a steady offset costs no lag, and
  the equalizer never sees a step. The host test follows +-300 ppm without a slip.
* **Superframe.** 12 slots of 180 symbols (360 ms). I-ISCH sits in superframe slots 0, 1, 4, 5, 8, 9 (location
  0/1/2, channel 0/1). S-ISCH (`0x575D57F7FF`) sits in slots 2, 3, 6, 7, 10, 11. Logical channel 0 owns slots
  0, 2, 4, 6, 8, 11; channel 1 owns 1, 3, 5, 7, 9, 10.
* **I-ISCH** is a (40,9) affine code. The published decoder tables list 39 words; this system sends others, so the
  generator was completed from the capture (rank-8 span, every word seen explained). Decoding: nearest word within
  7 bits.
* **DUID**: systematic (8,4), parity rows 1→7, 2→E, 4→B, 8→D; four dibits at slot dibits 20, 57, 142, 179.
* **Scrambling**: 44-bit LFSR seeded `WACN << 24 | SYSID << 12 | NAC`, output bit 43, feedback
  b43 ^ b33 ^ b19 ^ b14 ^ b8 ^ b3; 4320 bits per superframe; slot s bit i takes sequence bit `360 s + i - 20`
  (checked on the capture). Unscrambled DUIDs (12, 13, 15) are not descrambled.
* **MAC**: FACCH = RS(63,35) shortened to (45,26), 9 punctured parity symbols as erasures, CRC-12; SACCH (52,30),
  6 erasures, CRC-12; LCCH 180 bits with CRC-16. The decoder is the existing `core/fec/rs63.c` with one more code:
  same field (x^6+x+1) and roots (a^1 .. a^R). Used: MAC_PTT (call start, offset to the first 4V), MAC_END_PTT
  and MAC_IDLE (call over: back to the control channel), MAC_ACTIVE / HANGTIME (call alive).
* **Voice**: a 4V burst carries four 72-bit AMBE+2 frames (slot dibits 21, 58, 106, 143), a 2V burst two (21, 58),
  4 x 4V + 1 x 2V per superframe = 18 frames = 360 ms. The 72-bit frame uses **exactly the DMR 3600x2450 layout**:
  Golay(24,12) C0, PN-whitened Golay(23,12) C1, C2, C3, the same four-way interleave. Descrambled frames go straight
  into the DMR voice path (`ambeVoiceSink()`), as NXDN already does, so the radio's own AMBE+2 codec plays them.
  Encrypted calls (ESS algorithm not clear, or the grant's service options) are skipped as Phase 1's are.
* **Slot choice**: the grant's channel number names the logical channel: `slot = channel % slots-per-carrier`
  (2 for an H-DQPSK identifier); the carrier frequency is `base + spacing * (channel / slots)` (already in
  `p25_chan_hz`).
* **Weak signals and fades (dev67)**:
  - The equalizer trains on the known S-ISCH only while the ISCHs are being read (at most one slot missed), and
    adapts on decisions only after a good ISCH and only when the symbol is within 0.75 of a level from a decision
    (stop-and-go). In a fade it keeps what it learned instead of learning the noise.
  - A lock whose superframe place is known (a real lock, not a chance correlation) is kept for 24 slots (720 ms)
    without an ISCH (`P25P2_RX_FLY_SLOTS`; 8 otherwise). Sync slots passed that way move the sampling point by the
    timing loop's learned rate (`st.coasts`), so the call picks up at once after the fade.
  - A slot of ours whose DUID can't be read is played as voice when its ISCH was read, a voice burst was read within
    our last six slots, the same superframe place carried 4V or 2V a superframe ago, and at least half its frames'
    C0 (Golay 24,12) is within one bit error (`st.duid_guess`). Random bits pass that about one frame in 160.
  - The follower waits 2 s (`P25_FOLLOW_P2_HOLD_MS`) before a heard Phase 2 call counts as lost; MAC_END_PTT and
    MAC_IDLE still end it at once.
  - Simulator (`p25p2Test` `testWeak`, 20 ppm): the lock now holds at 10 dB; after a 300 ms fade at 18 dB only 8 of
    86 received frames fail (as a clean channel). Two fades close together (150 + 400 ms) still lose the lock once.
    Not yet checked on air.

## 3. CPU and memory budget

Per symbol (6000/s): 3 interpolator outputs x 8 MACs, 4-sample box sum, 10 equalizer MACs + 10 LMS updates, and a
20-term sync correlation per 24 kHz sample only while hunting or near an expected S-ISCH. About 0.6 M MAC/s while
locked, a few % of the CK803S. Integer arithmetic, Q-format as `dsp/fxp.h`. Burst work per slot (30 ms): descramble
(LFSR stepping up to 4320 bits), DUID, and for our slots RS or Golay. All on the radio task's 25 ms poll, which
drains the tap's 64 ms ring.

Memory: P25 today runs in the AMBE vocoder's lent memory (`HAL_VOCODER_LEND_BYTES` = 0x1C00 = 7168 B). Phase 2
voice needs that vocoder **running**, so the follower and engine cannot stay in its memory while a TDMA call plays.
The DM-32 has the room to stop borrowing: dev5 links 137,056 of 211,456 B RAM (64.8 %, FreeRTOS heap included). With
`CONFIG_P25_PHASE2` the P25 block moves to its own static RAM (about 7 KB) and the Phase 2 receiver adds about 1.5 KB
(equalizer and interpolator history, one slot of dibits, superframe state, counters). New total about 146 KB, 69 %.

## 4. Flow on a trunked channel

1. The control channel grant names a TDMA identifier. `consider()` now follows it (counted in `p25t.follows`, and
   `p25t.tdma` still counts TDMA grants seen), with the slot from the channel number.
2. The radio task closes the Phase 1 engine's air session, tunes the carrier, opens the tap, starts the DMR voice
   path, and feeds tap samples to the Phase 2 receiver at every poll.
3. Voice frames of our slot go to the voice path; each one keeps the follower's voice timer alive.
4. MAC_END_PTT / MAC_IDLE on our slot, or no voice for the follower's voice-lost time, sends the follower back to the
   control channel: tap closed, voice path stopped, engine reopened.

## 5. Tests

`overlay/tests/host/p25p2Test.c`: the codes against known words (I-ISCH from the capture and the published table,
DUID, LFSR against the published lfsr form, RS(63,35) with erasures and errors, CRC-12, CRC-16 on a captured LCCH
PDU), then the whole receiver on a synthesized superframe stream (H-DQPSK, discriminator, 3 kHz low-pass, 8 kHz,
noise) carrying known AMBE frames and MAC PDUs, checking frames bit for bit and the call's start and end.

The capture itself is not committed (no licence given on the page); `tools/p25p2/` holds the reference model used
for the table above.

## 6. Decoding on the PC

The radio stays the receiver and the PC decodes. On a two-slot channel the radio demodulates (section 2) and puts
every slot, both logical channels, into the debug link's Phase 2 slot tap: command 0x26, `core/debuglink/p2_tap.c`.
Each record is 51 bytes: a sequence number, the superframe place, the ISCH's corrected bits, and 180 dibits as
received. At 1.7 kB/s that fits the K1 cable beside the speaker tap. Its STATUS gives the scrambling seed (WACN,
system ID, NAC), the granted slot, the carrier and the talk group.

`tools/p25p2/p2pc.py --port COM17` reads the tap and does the rest: descrambling, DUIDs, FACCH/SACCH MAC (PTT with
talker, talk group and algorithm; END_PTT; IDLE) and the voice frames. `--frames` writes each 72-bit frame.
`--replay file.wav --seed WACN,SYSID,NAC` runs the same decoder offline on a recording, through the firmware's exact
demodulator. On the SigIDWiki recording, every slot with a known superframe place decodes its MAC (172 of 172).

Voice on the PC: `tools/p25p2/ambe.py` does the AMBE+2 frame's FEC (the firmware's, checked on its silence frame)
and hands the 49 bits to [mbelib](https://github.com/szechyjs/mbelib) (ISC licence; its README warns AMBE+2 may be
patented) through a small shim. The `p25p2-mbe` workflow fetches mbelib at a pinned commit and builds and tests
`p2mbe.dll` / `libp2mbe.so`; the library goes beside `ambe.py`. No codec is committed here or built into the
firmware. `p2pc.py --play` plays the granted slot's calls, `--wav FILE` records them. The radio still plays the call
through its own codec too.
