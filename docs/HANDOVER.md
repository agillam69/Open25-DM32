<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Handover: Open25-DM32 P25 trunking fork

Where the work stands, how it fits together, and how to carry on. **Kept up to date with every change** (same commit).

Last updated: 2026-12-02 — firmware `trunk-dev19` on the main line; Phase 2 being merged as dev20.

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
    P2["Phase 2 receiver<br/>p25p2_rx (equalizer, ISCH, MAC)<br/>(branch: feature/p25-phase2-dev16)"]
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
| `overlay/tests/host/` | Host tests (`p25TrunkTest.c`, ...) run by CI |
| `overlay/tools/build_classic.py`, `BUILD.md` | Version string `open25-classic-0.1.0-rc1-r15-trunk-devNN` |
| `sources.lock.json` | Pinned RadioFoundry revision + sha256 of every overlay file (CI refuses a mismatch) |
| `.github/workflows/classic-trunk.yml` | CI: `host-tests` and `firmware` jobs; the firmware artifact is the flashable `rfoundry_dm32.bin` |
| `tools/radio_console.py` | The console (screen, keys, audio, calls, recording, playback, Phase 2 menu, Codeplug menu) |
| `tools/codeplug_editor.py`, `tools/cpmodel.py` | Codeplug editor and the codeplug model (systems, channels, contacts, RX lists, zones) |
| `tools/build_console_exe.py` | PyInstaller one-file `Open25Console.exe` (`--no-p2mbe` for public builds) |
| `tools/make_release.py`, `tools/release/README.md` | Public download: firmware + exe + docs + licences + checksums, zipped |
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
| dev20 (in progress) | Phase 2 (TDMA) voice on the radio itself, merged from `feature/p25-phase2-dev16` |

## 4. Console and editor features

See `RADIO-AND-CONSOLE.md` for the full table. In short: radio screen and keys on the PC, audio, call history,
per-call WAV recording (all / only / except talk groups), in-app playback, settings, Phase 2 PC decode (needs the P2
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
| Phase 2 voice on the radio | Written and host-tested on `feature/p25-phase2-dev16` (dev16 base); being merged onto dev19 as dev20; **not yet tested on air** |
| Recording rules by talk group and channel | Being added to the console |
| Codeplug write from the in-console editor | Read and verify tested on a radio; write path unchanged but not yet run from the console |
| Public release | dev19 package built; rebuild after dev20 / console changes |
| Talk group lockout / hold from the console | Needs firmware support |
