<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Handover: Open25-DM32 P25 trunking fork

Where the work stands, how it fits together, and how to carry on. **Kept up to date with every change** (same commit).

Last updated: 2026-12-17.

**State:** latest release `open25-dm32-trunk-dev70` (2026-12-17, tag on main at 30998be; permit tone heard on the air on FM and DMR (user, 2026-12-20); FM call logging and recording not yet tried on the air). Before it, `open25-dm32-trunk-dev68` (2026-12-14, tag on main at 328a6e4): dev68 firmware (CI 49232447469),
console unchanged from dev53 (help file, RadioReference key built in). Zip sha256
9d9668e35277ef5f40e04dfc3837e18bad99984589473afede5bb3d66e34d578; self test ok except the PC Phase 2 decoder (left out).
The public build leaves Pager TX and the raw air bench out (see below). Before it: `open25-dm32-trunk-dev53` (2026-12-10).

**Released on main (2026-12-17): dev70** (commit d8fa9c5, CI 49964625727 green). Firmware: an APX-style talk permit tone (911 Hz pips made by
our own code, `radio/beep.c`), off by default, setting `apx_permit` (debug link setting 38, `rs_flags` 0x80), in Settings >
Sound and the console's Audio box. Console: FM calls in `calls.csv` (channel, MHz, length, peak RSSI), calls logged without
audio (`log_calls`), FM recording (`rec_fm`, off by default). The tone was heard on an FM and a DMR channel (user,
2026-12-20). Still to try: FM call logging, and play back one recorded FM call. No RadioReference file ever goes in this repository or a release.

**Released on main (2026-12-14): dev68.** Firmware only, the console is unchanged. dev68 adds DMR Tier III channels as zone scan stops: one stop per system (a zone's later channels of the system fold into the first, their talk groups join its list), the system's last confirmed control channel hunted first (10 min), listen only (nothing is sent while scanning); stopping the scan on the system puts the channel's own talk groups back. Host test `test_t3_scan`. dev67 adds explicit (multi-block) group voice grants and Phase 2 weak-signal work: the equalizer learns only from trusted symbols, a real lock rides out 720 ms without sync, lost voice headers inside a call are played when the frames read as voice, and a heard call gets 2 s before it counts as lost (simulator results in docs/p25-phase2.md). Neither is tested on air yet. dev64 adds the Custom Tools menu ported from RadioFoundry Down Under (MIT): P25 Site Finder, SmartScan, the POCSAG pager receiver (with a range scan that skips quiet channels, inbox, aliases, frequencies kept over power off) and Pager TX. Since 2026-12-14 the public build leaves Pager TX and the raw air bench out (CONFIG_PAGER_TX=n, CONFIG_AIR_RAW=n in tools/build_classic.py; they stay in the private build): the public firmware transmits only where a channel's own codeplug allows it. Also: Scan during dual watch returns to the user's own zone; scan activity counts passed-over DMR calls; the scan no longer walks the settings flash for channel tags and hot keys. Released 2026-12-14 (not yet run on a radio).

## 1. The system at a glance

```mermaid
flowchart LR
  subgraph AIR["On air"]
    CC["P25 control channel<br/>(TSBK grants, Motorola MBT/patches)"]
    VC1["Phase 1 voice channel<br/>(C4FM, IMBE)"]
    VC2["Phase 2 voice channel<br/>(H-DQPSK TDMA, AMBE+2)"]
  end

  subgraph RADIO["DM-32UV running the Open25 fork firmware"]
    RFIC["HR_C7000 receiver<br/>4800 bd 4FSK + FM receive copy (8 kHz tap)"]
    ENG["P25 engine<br/>p25_engine / p25_rx / p25_call"]
    FOL["Trunk follower<br/>p25_follow (hunt, hold CC, grants,<br/>RX lists, patches, dead channels, site scan)"]
    P2["Phase 2 receiver (dev20)<br/>p25p2_rx (equalizer, ISCH, MAC)"]
    VOC["Vocoders<br/>IMBE (P1) / AMBE+2 codec (DMR, P2)"]
    UI["Screen<br/>ui_screens: TG + name, From caller,<br/>last call"]
    CP[("Codeplug in flash<br/>channels, systems, contacts,<br/>RX lists, zones")]
    DBG["Debug link<br/>keys, screen, status, speaker tap,<br/>P2 slot tap"]
    CPS["CPS protocol<br/>(codeplug read/write, +0x700000)"]
  end

  subgraph PC["Windows PC (optional)"]
    CON["Open25Console.exe<br/>radio_console.py"]
    ED["Codeplug editor<br/>codeplug_editor.py + cpmodel.py"]
    P2PC["Phase 2 PC decoder<br/>tools/p25p2 (p2pc, ambe + mbelib)"]
    REC[("recordings/, calls.csv,<br/>logs/, settings")]
    DATA[("data/: your RadioReference<br/>exports, radio_ids.csv")]
  end

  CC --> RFIC
  VC1 --> RFIC
  VC2 --> RFIC
  RFIC --> ENG --> FOL
  RFIC -->|8 kHz tap| P2
  FOL -->|tune| RFIC
  ENG --> VOC
  P2 --> VOC
  CP --> FOL
  FOL --> UI
  ENG --> UI
  VOC --> SPK["Speaker"]
  DBG <-->|K1 programming cable| CON
  CPS <-->|same cable, port handed over| ED
  CON --- ED
  CON --> REC
  DATA --> CON
  DATA --> ED
  CON --> P2PC
```

**Receive only.** The trunked transmit side (registration, affiliation, voice requests) is compiled out
(`CONFIG_P25_TRUNK_TX ?= n`); systems made by the editor are listen only. Never change that without authorization for
the system.

## 2. Where things live

| Path | What |
|---|---|
| `overlay/core/p25/` | P25 engine, trunk follower (`p25_follow.c/.h`), TSBK decode, Phase 2 receiver (P2 branch) |
| `overlay/core/radio/radio_p25.c/.h` | Radio task glue: the view the screen reads, tuning, P25 names (dev18) |
| `overlay/core/radio/radio_sm.c` | Radio state machine; `p25_names()` looks up talk group and caller names |
| `overlay/core/ui/ui_screens.c` | Home screen: talk line, caller line, last call line |
| `overlay/core/ui/ui_menus.c`, `ui_svc_radio.c`, `ui_svc_stub.c` | Settings > P25 trunking: rows in `ui_menus.c`, the codeplug read/write in `ui_svc_radio.c`, test stubs in `ui_svc_stub.c` |
| `overlay/tests/host/` | Host tests (`p25TrunkTest.c`, ...) run by CI |
| `overlay/tools/build_classic.py`, `BUILD.md` | Version string `open25-classic-0.1.0-rc1-r15-trunk-devNN` |
| `sources.lock.json` | Pinned RadioFoundry revision + sha256 of every overlay file (CI refuses a mismatch) |
| `.github/workflows/classic-trunk.yml` | CI: `host-tests` and `firmware` jobs; the firmware artifact is the flashable `rfoundry_dm32.bin`, and `open25-classic-trunk-symbols` holds the same build's ELF and map (a crash record's pc / lr to a function and line: pyelftools on the ELF's DWARF line table) |
| `tools/radio_console.py` | The console (screen, keys, audio, calls, recording, playback, Phase 2 menu, Codeplug menu) |
| `tools/codeplug_editor.py`, `tools/cpmodel.py` | Codeplug editor and the codeplug model (systems, channels, contacts, RX lists, zones) |
| `tools/build_console_exe.py` | PyInstaller one-file `Open25Console.exe` (`--no-p2mbe` for public builds) |
| `tools/import_proscan.py` | A ProScan favorites export (Uniden) into the codeplug: receive-only FM, P25 sites as listen-only systems, a zone per list (radio runs 8 systems at most) |
| `tools/flash_wizard.py` | Console > Install or update firmware: stock route (codec merged from the user's DM32.01.01.049.bin, serial_loader, settings area claim) or update (backup, rfoundry flash) |
| `tools/rr_client.py` | RadioReference database web service (SOAP over HTTPS): talk groups, categories, sites, saved as the export CSVs |
| `tools/make_release.py`, `tools/release/README.md`, `tools/release/SETUP.md` | Public download: firmware + exe + docs + licences + checksums, zipped |
| `tools/p25p2/` | Phase 2 PC decoder, reference model, mbelib shim (`p2mbe.dll` is built by CI, never committed) |
| `RADIO-AND-CONSOLE.md` | Feature table: what runs on the radio, what needs the PC |
| `docs/HANDOVER.md` | This file |

## 3. Firmware history (main line `feature/p25-trunking`)

| Version | What it added |
|---|---|
| dev5 | P25 Phase 1 trunking, 64 control channels per system, second settings block |
| dev6-dev7 | RX group lists; Follow all |
| dev9-dev11 | Site scan |
| dev13-dev16 | Motorola grants, link control, patches; whole transmissions (2 s linger) |
| dev17 | Dead voice channels skipped 15 s; another site's voice ignored |
| dev18 | Call screen: talk group name, "From" caller, last call |
| dev19 | Last call line drops words before cutting numbers |
| dev20 | Phase 2 (TDMA) voice on the radio itself (radio's AMBE+2 codec), merged from `feature/p25-phase2-dev16`; P2 slot tap to the PC |
| dev21 | Phase 2 followed only for the channel's own talk groups (not Follow all); a silent Phase 2 talk group rests 60 s |
| dev22 | Radio menu Settings > P25 trunking (system options saved in the codeplug); Phase 2: 2.5 s to first lock, counters in the status (p25p2.sum) and the console log |
| dev23 | Site preference: keep a site that delivers the channel's calls, go back to it first, dwell there longer |
| dev24 | Raw Phase 2 capture: the next Phase 2 call's first 1.5 s of tap samples kept in RAM (24 KB), read by the console (Phase 2 menu) into recordings/p2raw/ for offline demodulator tuning |
| dev25 | Zone scan stops on P25 trunked channels (scan_trunk: 1.2 s to find the control channel, up to 3.5 s for a grant, holds on a followed call; dual watch still leaves them out); per-channel control channel memory (radio_p25 trunk_mem, p25_follow_mem_t: hunted first, taken without the identity wait for 10 min); talk group lockout (16, RAM) and hold in the follower, side key functions Lock out TG / Hold TG (KEYFN 20 / 21), debug link DL_CMD_TG 0x28 (tg_ctl.c) |
| dev26 | Found on air with dev25: a zone scan of trunked channels hung the radio task (watchdog hang reset; crash pc resolved with the new CI symbols artifact to tune() from scan_step): a trunked channel's start holds the radio task about 1.5 s, the stop's clock was taken before it, so the scan stepped on at once and two starts back to back starved the idle task. The first poll after a step onto a trunked channel now restarts the stop's clock; `p25.begin_ms` (last, longest) in the view measures a start |
| dev30 | A trunked start (`p25.begin_ms` ~1.4 s) read the system's control channels and plan rows one entry per call, each call walking the settings area again and re-checking it whole: ~70 000 flash reads for MMR's 38 entries (counted PC side on the codeplug). One walk, sorted by entry number as before: ~7 000. On air: `p25.begin_ms` 143 ms (was 1 400), MMR zone scan still follows calls, 0 resets. Published as pre-release `open25-dm32-trunk-dev30` |
| dev31 | Phase 2 tap stall watch: no tap samples for 100 ms on a visit keeps the tap's counters (halves, overruns, no_half, sys_ints, sys_stuck) and the chip's WORK_MODE, SYS_INTERP_MASK/LIST, AUDIO_CONTROL, FM_ADDR_SW, LAYER2_CONTROL (and the same at the visit's start), the first voice frame's time and halves; then the copy set-up is written again every 100 ms (rearms, rearm_ok). Longest wait between polls (gap_max). Debug link `p25p2.tap` (p25 section, after `p25p2.sum`); the console's trunk log adds it to a Phase 2 call's line. CI now prints the firmware build log's tail on failure |
| dev32 | P25 site scan keeps a strong site: the system's roam level (codeplug roam_dbm, 0 = the radio's roam setting) is used at last. radio_sm hands the receiver level to radio_p25_level each status poll; trunk_service passes it to p25_follow_level (smoothed, control channel only), which restarts the site's dwell while the level is at or above the roam level. Host test testSiteScanRoamLevel. CI 47249200154 green, C:/o25/fw32 (local), not flashed. |
| dev33 | DMR Tier III trunking switched on in the classic build, receive only (CONFIG_DMR_TRUNK=y, CONFIG_DMR_TRUNK_TX=n): the upstream engine (core/dmr/trunk, docs/spec/dmr-trunking.md), FID 0 ETSI only. cpmodel/editor: New DMR system (listen only, options learn identity + every talk group's grant + emergency; control channel color code; Tier III channel entries with a color code octet), DMR systems in New channel / Make trunked (kind 1). A Tier III channel needs a DMR ID (the system's own ID or the radio's). Not flashed; on-air target Capacity Max (may use non-FID-0 signaling: to be seen); Connect Plus is not Tier III. |
| dev34 | Phase 2 follow fix: p2_voice / p2_mac stamp with the poll's time (p2.now); p25_follow elapsed() signed (a stamp after now has just happened); tap stall watch signed (no false stall at a visit's start); p25TrunkTest case. Published 2026-12-06 as pre-release `open25-dm32-trunk-dev34` (commit 76fcb6f, CI 47605983965). |
| dev35 | Phase 2 caller follows each PTT (p25TrunkTest case), `p25t.slot`, console and editor work above. Full release 2026-12-08. |
| dev36 | Source only, no release yet. Firmware: Motorola patches 24 of 16 talk groups (was 8 of 6), the one named longest ago makes room, a member expires after 90 s of heard control channel, lockout looks inside a patch. Console: recordings named, found and exported (tools/recordings.py), file name pattern, dual watch buttons (two channels of one zone, not trunked). Editor: 1345x792, two-box zone editor. The console is still receive only. |
| console after dev36 | Released in dev35-r3. A change of speakers in Settings > Audio applies at once, no restart (Player.move) |
| dev53 | Released 2026-12-10 as `open25-dm32-trunk-dev53`. The base is now RadioWorks v1.4.0 (a RadioFoundry edition, MIT) instead of RadioFoundry. Debug link commands moved to 0x60-0x63, so it needs this console, and this console needs dev53 (an older radio gets no sound, only the hint to update). Firmware: screen styles, scan lists, GPS, air band AM receive, dual watch across zones with A/B, DMR Tier III table of 64 channels, LCN probe (view sections 39, 41, 42), birdie skip and scan activity log (40), quick jumps (settings key 0x8100), boot picture (0x8101), Motorola-style tones, faster menus. Editor: LCN table, Add found channels, boot screen, quick jumps, air band import. Console: Scan activity, Dual A/B, DMR calls listed. RAM 89.9%, UI task stack 4 bytes free: anything deeper in the UI needs a stack change first. Build the console with RadioWorks' tools folder (`--rfoundry-tools`) |
| help (after dev53) | docs/help/HELP.md (made into index.html by tools/help_build.py, needs `pip install markdown` at build time) with screenshots of a made-up demo codeplug; Help menu and F1 in the console, F1 in the editor (tools/help_open.py; the exe carries docs/help and copies it to <data folder>/help); make_release.py puts it in the zip as help/. Fix: cpmodel zone_delete of zone 0 wrote 0xFF over 0x806F (the zone layout byte, inside zone 0's members), so the editor and the radio read every zone in the old 16-channel layout; members are now zeroed. Retake screenshots with C:/o25/help-work/pcshots.py (PrintWindow, temporary OPEN25_HOME) |
| dev29 | Found on air with dev28: the MMR scan stop (one stop, no resets, no follower restarts) followed no call in 8 min: its group set filled at 64 of the zone's 117 listed groups, and the system's voice is Phase 2, which is followed only for listed groups (not through Follow all), so 170 two-slot grants in 4 min were refused. The set holds 128 |
| dev28 | Found on air with dev27: every trunked stop locked, but six channels of one system each restarted the follower (~1.9 s) and listened ~4.7 s for their own talk groups only; no call followed in 8 min. A zone scan now folds a system's later channels into the first one's stop (up to 2 systems), whose follower listens for all their talk groups (collected one channel per poll); as the zone's only stop it keeps its control channel between listens. `p25.scan_groups` in the view |
| dev27 | Found on air with dev26: a zone scan's trunked stops each hunted the control channel list from the top and rarely locked within a stop. The control channel memory is kept per system (any channel's visit serves the others) and an unanswered hunt keeps where it got to (unverified, NAC 0) |

## 4. Console and editor features

See `RADIO-AND-CONSOLE.md` for the full table. In short: radio screen and keys on the PC, audio, call history,
per-call WAV recording (rules by talk group and channel, both or either), in-app playback, settings, Phase 2 PC decode (needs the P2
firmware tap and `p2mbe.dll`), error and crash logs, and the codeplug editor in a console window (read / write the
radio with the port handed over, talk groups, RX group lists, RadioReference CSV import, add a call's talk group).

## 5. How to

**Build firmware:** push to `feature/p25-trunking`; CI builds. Locally only with the C-SKY toolchain (`BUILD.md`).

**Change an overlay file:** edit it, then refresh its sha256 in `sources.lock.json` (bytes, LF endings) and check with
`tools/prepare_upstream.read_lock()`. A version bump touches `BUILD.md`, `overlay/tools/build_classic.py` and the lock.

**Flash:** back up the codeplug first (`cps_client.py --port COMx --offset 0x700000 --regions codeplug read FILE`),
close the console, then `rfoundry flash rfoundry_dm32.bin --board dm32 --port COMx`.

**Console exe:** `python tools/build_console_exe.py [--no-p2mbe]`; check with `Open25Console.exe --selftest`
(`logs/selftest.txt`).

**Public release:** `python tools/make_release.py --firmware path/to/rfoundry_dm32.bin`; it refuses private files.

**Never commit:** logs, recordings, codeplugs, backups, settings, `radio_ids.csv`, RadioReference exports,
`p2mbe.dll`. Stage files by name.

## 6. Open work

| Item | State |
|---|---|
| Phase 2 voice on the radio | Fixed in dev34 and checked on air (1480 of 1480 frames played). The cause was the follower's clock, not the tap (section 8). Open: patched Phase 2 calls on air |
| Codeplug write from the in-console editor | In-process read, write and verify all tested on a radio (2026-12-02: site scan turned off, 6 bytes, verified) |
| Licence | From 2026-12-19 (after dev70) this fork's own work is PolyForm Noncommercial 1.0.0 (LICENSE, LICENSES/PolyForm-Noncommercial-1.0.0.txt); upstream parts keep MIT. Own files: SPDX `PolyForm-Noncommercial-1.0.0`, or `MIT AND PolyForm-Noncommercial-1.0.0` where RadioFoundry's copyright line is also there; tylerwatt12's files stay MIT. Releases up to dev70 stay MIT. Lets a noncommercial-only component (e.g. va3bpf's AMBE+2 vocoder) be used; mind DVSI patents |
| Public release | `open25-dm32-trunk-dev70` (2026-12-17) is the latest (dev68 before it). The README has a short RadioReference section; keep it in step with `tools/release/RADIO-REFERENCE.md`. make_release.py refuses file names with radioreference / recordings, so help pictures avoid them |
| Site choice | dev23 site preference checked on air (2026-12-02): held metro site 1-9 for 10 min with 16 calls followed and 1 hunt (dev21 with scan: 23 hunts in 4 min). Keep watching over a day |
| Talk group lockout / hold from the console | Done (dev25, on the radio since 2026-12-03): right click a call, Radio > Locked-out talk groups; resent on connect |
| RadioReference download | Done: checked against the live service 2026-12-08 |
| Trunked scan on air | Works since dev29: one stop per system, calls followed, 0 resets in an hour. dev30 cut a trunked start from 1.4 s to 0.14 s. Open: show the folded channel's name on a followed call |
| DMR Tier III / Capacity Max follow | Voice checked on air (2026-12-05) with the site's real LCN to frequency table. This build holds 8 channel entries per system; a whole site needs more |

## 7. Compared with ProScan (24.15, checked 2026-12-02)

ProScan is the reference PC program for Uniden scanners. What it has that this project does not yet, most useful first:

| Gap | ProScan | Here now | Where it would go |
|---|---|---|---|
| Call history that lasts, hit counters, search | history log with start, duration, avg RSSI, service type, hit counts (TG/UID), notes, reset at midnight | Calls panel for the session; calls.csv on disk (P25, DMR and FM, recorded or not; dev70), not loaded back | console |
| Alerts | alert light and colours by talk group / service type | none | console (sound, Windows notification, row colours by RadioReference category) |
| Remote listening | web server with live audio and recordings, Broadcastify / Icecast source, remote control over IP | none | console (local web page; optional Icecast source) |
| Recording housekeeping | MP3 or WAV, max length, auto-delete by age, ID3/WAV tags, network drives | WAV, shortest kept, any folder | console |
| Unit ID log | UID logging with lookup ranges, hit counts | names from radio_ids.csv in history | console |
| Per-call signal | average RSSI per hit | RSSI on screen only | console (from the view) |
| Site map | Google Maps of sites | sites in the log only | console (RadioReference site lat/lon) |
| Band scope / waterfall | on SDS models | P25 scan only | limited by the radio (not an SDR) |

Already here and not in ProScan: trunking in the radio itself, Phase 2 on the radio (receiver) and PC decode, recording rules by
channel, RadioReference talk groups straight into the radio's codeplug, encrypted calls kept out of recordings, open source.

## 8. Earlier notes

Findings as they were written, newest first; later ones correct earlier ones.

2026-12-08 — dev35-r2 published, `open25-dm32-trunk-dev35-r2` (same dev35 firmware; console icon, MMR-RMR.md and RADIO-REFERENCE.md, licences of the bundled Python parts, `--rr-key-file` for a built-in RadioReference key, editor keeps a transmit shift; build: `make_release.py --firmware ... --rev 2 [--rr-key-file FILE]`; the RadioReference download checked against the live service). Before that: dev35 published as a full release `open25-dm32-trunk-dev35` (commit 54ce3e3, CI 47927517155): a Phase 2 PTT updates the caller, `p25t.slot` in the debug view, console names Phase 2 calls from it, `--port auto`, editor zone / channel editing, imports, Unit IDs. Not run on a radio: this exact firmware file, and Unit IDs > Write to radio (off, `UID_RADIO_WRITE`). README rewritten with install steps on `main` and here; CREDITS.md added. 2026-12-06 — dev34 published as pre-release `open25-dm32-trunk-dev34`: Phase 2 calls no longer end at their first voice frame. The radio task read its time, then polled the Phase 2 tap; a voice frame was stamped with a later hal_millis(), and the follower's tick, with the older time, saw now - t_good wrap (unsigned) to about 49 days and left the call as voice lost about 16 ms after its first voice frame (the 'tap stops after the first voice frame' finding below was this, not the tap). Fix: the receiver's hooks use the poll's time (p2.now), p25_follow elapsed() is signed, the tap stall watch compares signed; p25TrunkTest covers it. Verified on air with the same fix: 1480 of 1480 frames played, 0 drops, whole calls followed. Before that, 2026-12-05 — Capacity Max voice verified on air: with the site's real LCN to frequency table (taken from a scanner programming file; 12 channels including the TSCC), Tier III follows play clear voice (calls played, voice on the granted slot with base station sync, the LCs naming the granted talk group). The earlier silence was a wrong table, not the receive path. Following a whole site needs more than the classic build's 8 channel entries per system. Before that: dev33 published as pre-release `open25-dm32-trunk-dev33` (Phase 2 tap stall watch, P25 site scan roam level, DMR Tier III receive). DMR Tier III on a Capacity Max system: the radio camps on the control channel and decodes its grants, but no voice is heard on a follow because the grants name logical channel numbers (LCNs) with no frequency rule. The earlier "no voice bursts" result came from a fixed plan that sent LCN 29 to the control channel itself, a dedicated two-slot TSCC carrying only signalling (C_ALOHA, C_BCAST). Ten LCNs heard on one system fit no base + n x step rule over its known frequencies (best 3 of 10, chance level), and RadioReference lists no LCNs for it, so following such a system needs an explicit LCN to frequency table, learned or entered. Earlier notes: radio on `trunk-dev33` (flashed 2026-12-04; the latest published pre-release is dev30): a Phase 2 tap stall watch. The editor's RadioReference download now also offers to add the P25 system itself (WACN, System ID, every site's control channels from getTrsDetails / getTrsSites, use c/a/d), or the control channels an existing one lacks. Site scan note: with a system's whole control channel list and SITE_SCAN on, the radio leaves a strong site every few seconds (2.5 s dwell) for weak ones; P25_TSYS roam_dbm is stored but not used yet. Offline finding (2026-12-04): with each capture's own NAC (the old baseline used 168 for all; most are 166) the MAC decodes 230 ok / 94 bad, so the receiver is not the main fault. The tap's samples stop within about 16 ms of the first Phase 2 voice frame going to the voice path, in every voiced capture; the visit then ends on voice lost (3.7 frames played per call). dev31 records the tap and the chip's registers when that happens and writes the copy set-up again. DMR Tier III on air (2026-12-04, dev33): on a Capacity Max system a listen-only system with control channels at colour code 0xFF camps and confirms (identity and colour code learned from the air), so its control signalling is decoded; but its grants name LCNs the radio can't place (no channel plan learned from the control channel), so no call is followed yet. With a fixed plan (12.5 kHz steps, simplex, derived from two control channels' LCNs) every grant maps and the radio follows calls and returns, but the DMR call core receives no bursts during a follow (rx_calls 0, voice bursts 0), even on the control channel's second slot. Next: find why a Tier III follow doesn't feed the call core.
