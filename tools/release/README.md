<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Open25-DM32 P25 trunking (fork build) — {VERSION}

An **unofficial, experimental** firmware build for the Baofeng DM-32UV from the community fork of Open25-DM32
Classic (branch `feature/p25-trunking`), plus a Windows console for listening through the programming cable. It is
not a release of the original Open25-DM32 project, which is retired, and not a RadioFoundry release.

**Receive only.** P25 trunking follows a system's control channel and its voice grants; zone scan mixes trunked,
P25 conventional and FM channels. The trunked transmit side (registration, affiliation, voice requests) is compiled
out. Encrypted calls are skipped. Phase 2 (TDMA) calls of the channel's own talk groups play on the radio
(experimental).

**Start with `SETUP.md`**: install the firmware from Baofeng's stock firmware with the console's wizard, program a
system (by hand, from a RadioReference export, or downloaded with your RadioReference Premium account), scan and
listen. The download has no channels, talk groups or codeplug of anyone's: the radio starts empty.

> Flashing firmware can leave a radio unusable until it is flashed again. Back up your codeplug first. Use at your
> own risk; there is no warranty (see LICENSE).

## What is in this folder

| File | What it is |
|---|---|
| `SETUP.md` | Step by step: install the firmware, program a system, scan, listen |
| `RADIO-REFERENCE.md` | Downloading a system with your RadioReference Premium account |
| `MMR-RMR.md` | Adding Victoria's MMR and RMR networks |
| `firmware/rfoundry_dm32.bin` | The radio firmware ({VERSION}), without the voice codec (the wizard merges it from Baofeng's file on your PC) |
| `Open25Console.exe` | Windows console: the radio's screen and keys, its audio on the PC, call history and recording, and the codeplug editor |
| `FEATURES.md` | What runs on the radio and what needs the PC |
| `SHA256SUMS.txt` | Checksums of every file here |
| `CREDITS.md` | The projects this is built from |
| `LICENSE`, `LICENSES/`, `notices/` | Licences |

## 1. Flash the firmware

**Console > Install or update firmware...** in `Open25Console.exe` does it, from stock or as an update (SETUP.md,
step 1). By hand, with RadioFoundry's tools: `rfoundry flash firmware/rfoundry_dm32.bin --board dm32 --port COM5`
updates a radio already on Open25 or RadioFoundry (back up the codeplug first); from stock, RadioFoundry's
`dm32_migrate.py flash --image firmware/rfoundry_dm32.bin --codec-from DM32.01.01.049.bin`.

## 2. Program a trunked system

SETUP.md, step 3: the codeplug editor (Codeplug menu) reads the radio, takes talk groups typed in, from a
RadioReference CSV export or downloaded from RadioReference, and writes the radio back (backing it up first).

## 3. Listen on the PC (optional)

Start `Open25Console.exe`, pick the cable's port and Connect. The window shows the radio's screen and keys; the
radio's audio plays on the PC. Calls are listed in the Calls panel and, with Record on, saved as WAV files.

The console keeps its settings, logs and recordings in the folder it runs from (or `OPEN25_HOME`). For talk group
and site names, put your own RadioReference exports in a `data` folder beside it: `trs_tg_<system id>.csv` and
`trs_sites_<system id>.csv`. For radio (unit) names, an optional `data/radio_ids.csv` with the header
`Radio Name,Radio ID`. None of these lists are shipped.

Phase 2 voice on the PC is not in this build (it needs the AMBE+2 decoder, mbelib, which carries a patent notice;
see `tools/p25p2` in the source). The radio plays Phase 2 itself.

## Source

Source, build instructions and the full change history are in the fork's `feature/p25-trunking` branch
({COMMIT}). The firmware was built by its `classic-trunk` GitHub workflow.
