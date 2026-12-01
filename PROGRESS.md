<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Personal radio and console development handover

Status recorded December 1, 2026. This is unreleased personal development based on Open25-DM32 Classic and
RadioFoundry. Preserve LICENSE, AUTHORS, CONTRIBUTORS, LICENSES, notices, and existing source attribution when
copying or moving this repository. Making the repository private does not change inherited license obligations.

## Current outcome

- The owner reported that audio was clear on the radio and subsequently working perfectly through the PC console.
- The owner still reports broken console layout and a radio image that drops or stops updating. **Visual work is
  not complete or accepted.** Earlier GUI construction and geometry tests did not establish visual correctness.
- P25 WAV recording is implemented and covered by temporary-file tests. It is disabled by default. A saved live
  recording and its perceived loudness have not yet been confirmed by the owner.
- No firmware build, flash, codeplug read/write, RF transmission, or operational-system registration was performed
  during this console development session. Opening the receive-only console does send its existing debug-link
  commands, including its Motorola-decode switch.
- No Windows executable has been produced. Phase 2 has not been integrated into the console.

## Repository baseline and migration

Work started on `fix/trunk-rx-group-list` at `cca83e3`. It already contained the receive-only trunking and dev16
work described below. Implementation and handover commit `9f03ae8` was pushed to that work branch and fast-forwarded
into `agillam69/Open25-DM32` on `main`, as explicitly selected by the owner. No history was rewritten.

On December 1, 2026, `agillam69/Open25-Radio-Console` was created as a standalone repository and verified **PRIVATE**
through GitHub. The public fork was preserved. The complete reachable history for `main`, `fix/trunk-rx-group-list`,
`feature/p25-trunking`, `feature/p25-phase2`, and `feature/p25-phase2-dev12` was pushed to the private repository,
along with the seven existing source tags. Phase 2 branches were preserved, not merged into the application.
GitHub issues, pull requests, release assets, repository secrets, and local radio data were not migrated.

The verified remote layout is `origin` for the private development repository and `fork` for
`agillam69/Open25-DM32`. Local `main` tracks `origin/main`, and GitHub CLI resolves this checkout to the private
repository. Both main branches contain the documented implementation; subsequent personal development should
normally be pushed only to the private origin unless the owner requests another public sync.

The working directory was deliberately not deleted or physically moved. It is also the running console's source
path, so a physical move would require an explicitly coordinated restart. The console and local data remain in
place; only the Git development destination changed. License and attribution files were preserved.

## Inherited firmware work, not revalidated in this session

The baseline branch includes P25 Phase 1 trunk following, Motorola grants/link control/regroups, RX group-list
filtering, site scanning, an initial voice-gate change, and codeplug-controlled voice-channel linger. The dev16
linger is opt-in through system option bit 5; it is not always active. Motorola automatic enable is a separate
codeplug option. The pasted handover claimed an earlier dev16 flash and passing host/CI results, but those claims
were not independently reproduced in this session. Firmware changes are not part of the new console patch.

The current P25 loader supports 64 control-channel entries per system configuration, 16 identifier-plan rows,
and 32 additional RX-list talkgroups. Frequency entries are not the same as sites. The supplied MMR CSV contains
71 site rows and RMR contains 244, so an unrestricted all-sites configuration is not established. Both systems can
be stored, but one receiver follows one call at a time. Regional site-bank design remains open.

The current Classic preset disables DMR trunking. Upstream contains ETSI Tier III support, which is not proof of
support for every proprietary DMR trunking variant. Conventional DMR scanning and the specific supplied networks
need separate on-air verification. The 7762 and 10107 CSV exports do not identify their full trunking protocols.

## Console changes implemented

### Audio transport and playback diagnostics

Status refreshes now service speaker-tap audio between the core, channel, P25, and trunking status sections. The
frequency-scan screenshot path also observes the audio-priority guard. Silent PCM blocks no longer automatically
count as speech when deciding whether to postpone a screenshot; decoded amplitude above 32 counts as activity.
The existing 8 kHz mono player, 160 ms initial fill, playback gain, mute, and backlog policy otherwise remain.

An optional audio panel and status snapshots expose firmware-written/dropped blocks, received blocks, sequence
loss/resynchronization, maximum read duration, maximum read-to-read interval, PC queue depth, discarded samples,
buffer run-dry events, and device output underflows. Normal status polling logs counters about every five seconds.
These values are cumulative: tap measurements reset on reconnect; PC measurements reset when the player is made.
A buffer running dry at a call's end is normal. Firmware drops and sequence gaps overlap and must not be added as
independent losses. Silent PCM can be dropped while screenshots are transferred; totals alone do not measure lost
speech. Later live logs still showed tap drops, and some calls showed radio-side voice-loss events and site hunting.

Audio startup previously translated every debug-link failure into a false claim that firmware lacked the speaker
tap. It could then leave audio disabled across reconnects. Only an explicit unknown-command response now disables
audio for that connection. Other startup failures preserve the actual error and retry through reconnect. Successful
startup is logged. No claim is made that changing error reporting fixes poor RF reception.

### Screens and layout: implemented changes, unresolved result

The console has an initial screenshot attempt, retention of the last accepted image, validation of pixel length,
and rejection of unstable screenshot results. Screenshot/debug-link image errors no longer automatically tear down
a working audio connection. Screen status distinguishes audio-priority pauses, a changing radio image, and refresh
failure. Screenshots remain postponed during audio; a frozen last image during speech is intentional, not live video.
The displayed image can lag the live status text below it.

An independent screen area and right-hand control sidebar replace the original multi-row image span. Fit-to-window
zoom, a Display menu with 1x/1.5x/2x choices, resizing, scrollbars, and wrapped status text are implemented. GUI
construction/geometry checks ran at normal size and 600x450. The latest owner screenshots still show poor layout
and missing/new controls inconsistently. Confirm the exact running source/version and reproduce on the owner's
Windows display before calling these changes fixed. A screenshot capture error was observed being handled without
an audio reconnect; this is not visual acceptance or proof that every dropout is resolved.

### Existing-profile selector

Listening > Select programmed channel opens a separate searchable dialog. It reads a local codeplug snapshot,
filters by system/name, and offers saved receive-only P25 trunking channels. It excludes snapshot entries with
transmit enabled at channel/tag/system level. Selection uses zone/channel operations, not a manually tuned voice
frequency, so the programmed profile retains trunk following.

The snapshot must match the radio. The backend's codeplug-type/zone-count check is only a basic mismatch check,
not full identity validation. A stale snapshot can select another live channel. The dialog warns and asks for
confirmation, and the live channel display must be checked. No codeplug is written by this selector. A profile
may include an RX group list or Follow all; this is not an arbitrary single-talkgroup hold. Arbitrary database
selection, agency filtering, temporary hold/skip/resume, and radio-side menu changes remain unfinished.

### Optional encryption information

Show encrypted-call info (PC) is off by default; `--show-encrypted-info` enables it at launch. It displays the
current or explicitly historical voice encryption flag, destination/source IDs from that voice snapshot, the last
encrypted talkgroup refusal, and encrypted-grant skip count when reported. Unknown metadata is not labeled clear,
and an unrelated source ID is not attached to a refused grant. The display does not change filtering or tune calls.
Algorithm and key IDs are not exposed by the current view. There is no decryption, key loading, or registration.
A compatible radio ID is not a cryptographic key. Phase 2 support would not decrypt encrypted calls.

### P25 WAV recording

Record P25 calls (PC) is off by default. Recording folder chooses a destination; the local deployment defaults to
`C:\o25\recordings`. It consumes decoded PCM before PC volume/mute, and saves 8 kHz, mono, 16-bit WAV files with time,
channel, talkgroup, source, and a unique suffix. Disk writing and level adjustment run in a background executor.
Speech samples target -20 dBFS RMS with a -1 dBFS peak ceiling and at most 4x amplification; near-silence is not
boosted. This is file-level adjustment, not a change to live radio or PC playback. "Medium" is not a guarantee of
identical perceived loudness for every speaker or playback device.

A bounded pre-roll helps compensate for status-poll delay. Recording boundaries are inferred from status, not
sample-accurate grant timestamps. A linger can combine close replies into one session, and polled metadata can miss
short calls or source changes. Files split after about two minutes; pending writes are bounded and a full backlog
reports that recording stopped. Encrypted or inactive calls identified by the available status are not started.
Stopping/disconnecting flushes the current buffer. A normal application exit allows pending writer tasks to finish;
force-killing the process can lose pending recordings. Recording during the separate frequency-scan path is not
qualified. Per-talkgroup filters, history/playback, and persisted recording preferences are not yet implemented.

## Local deployment and verification

The working console was launched directly from this checkout's `tools/radio_console.py` with the existing Python
environment, `--port COM17`, `--rfoundry-tools C:/o25/upstream/tools`, and `OPEN25_HOME=C:\o25` to retain names/log
locations. `C:\o25\radio_console.py` is a separate older copy and is not automatically synchronized. Do not start
both copies or assume a shortcut points to the latest source. Do not stop an active console without the owner's
approval. There are normally two related Python processes from the virtual-environment launcher; that alone does
not prove duplicate independent consoles.

The most recent approved restart loaded the recording and visual changes. Its log confirmed speaker-tap startup
and continuing status/audio counters. The owner subsequently reported unresolved visuals. Verify the live launch
path and visible menus before making another deployment claim.

Run software regressions from the repository root:

```sh
python -m unittest discover -s tools -p 'test_*.py'
git diff --check
```

The latest run passed **48 tests** in `tools/test_radio_console.py` and `tools/test_audio_recording.py`. NumPy-dependent
tests skip when NumPy is absent; verify they actually execute in the console environment. Tests cover scheduling,
startup-error classification, screen retention/fit calculations, metadata, selector controls, playback diagnostics,
normalization, temporary WAV output, preroll, call splitting, disable/flush, and file-write error reporting. GUI
smoke checks created windows without connecting to hardware. No firmware host suite, RF qualification, packaged
executable test, or completed live-recording loudness test was run in this session. Logs, CSVs, images, backups,
recordings, proprietary codecs, and secrets must not be added to Git.

## Ordered remaining work

1. Reproduce and fix the owner's Windows layout and radio-view complaints while preserving clear audio. Add a
   visible runtime version/source identifier so stale windows are obvious; test with real radio-sized frames and
   expanded panels, not just window construction. Confirm the result with the owner.
2. Enable recording through the UI on an approved call, verify the saved WAV and perceived medium level, and improve
   recording-state/error feedback and call-boundary precision. Do not silently enable continuous recording.
3. Implement configurable MMR/RMR selection: radio CFA/FRV profiles, PC CFA/FRV/SES profiles, arbitrary talkgroup
   selection, hold/list modes, and regional site banks without breaking control-channel/voice-grant following.
   Mode support must be checked per call, not per agency; several MMR FRV entries are Phase 1.
4. Import the supplied CSVs robustly. Site exports have unquoted extra frequency columns; an existing DictReader
   path can ignore them. One 10107 row contains 48.062500 among 485-505 MHz entries: flag it, do not guess a correction.
   Validate data, storage limits, and site priorities before proposing a codeplug write.
5. Identify and assess the DMR systems and conventional scanning separately. Keep monitoring receive-only; do not
   enable registration or transmit as a workaround.
6. Add recording filters/history, saved settings, and usable configuration menus with labels distinguishing PC-only,
   temporary radio, and persistent codeplug changes.
7. Review the separate Phase 2 branches after the Phase 1 baseline is accepted. Do not claim they include dev16 or
   merge them blindly. Integrate clear Phase 2 decoding, status, audio routing, and recording as a separate stage.
8. Run integration tests and package a Windows executable, including dependencies, attribution, and clean-machine
   tests. Do not bundle recordings, radio backups, secrets, or prohibited codec material.

Firmware flashes, codeplug writes, and further console interruptions remain separate owner-approved actions.
