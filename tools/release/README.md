<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Open25-DM32 P25 trunking (fork build) — {VERSION}

An **unofficial, experimental** firmware build for the Baofeng DM-32UV from the community fork of Open25-DM32
Classic (branch `feature/p25-trunking`), plus a Windows console for listening through the programming cable. It is
not a release of the original Open25-DM32 project, which is retired, and not a RadioFoundry release.

**Receive only.** P25 Phase 1 trunking follows a system's control channel and its voice grants. The trunked
transmit side (registration, affiliation, voice requests) is compiled out. Phase 2 (TDMA) and encrypted calls are
skipped.

> Flashing firmware can leave a radio unusable until it is flashed again. Back up your codeplug first. Use at your
> own risk; there is no warranty (see LICENSE).

## What is in this folder

| File | What it is |
|---|---|
| `firmware/rfoundry_dm32.bin` | The radio firmware ({VERSION}) |
| `Open25Console.exe` | Windows console: the radio's screen and keys, its audio on the PC, call history and recording, and the codeplug editor |
| `FEATURES.md` | What runs on the radio and what needs the PC |
| `SHA256SUMS.txt` | Checksums of every file here |
| `LICENSE`, `LICENSES/`, `notices/` | Licences |

## 1. Flash the firmware

You need RadioFoundry's tools (Python) and the DM-32 programming cable. Install them as
[RadioFoundry's documentation](https://github.com/RadioFoundry/RadioFoundry) describes, then:

```
rfoundry flash firmware/rfoundry_dm32.bin --board dm32 --port COM5
```

(your cable's COM port in place of COM5). Back up the codeplug before you flash, with RadioFoundry's
`tools/cps_client.py`:

```
python cps_client.py --port COM5 --offset 0x700000 --regions codeplug read my-codeplug-backup.bin
```

## 2. Program a trunked system

Start `Open25Console.exe` and open **Codeplug > Read from radio** (nothing else to install). In the editor:

- **Trunked systems:** add a P25 system and its control channels.
- **Talk groups:** add them by hand, or **Import RadioReference CSV** (your own `trs_tg_<system>.csv` export).
  Their names are what the radio shows on its call screen.
- **RX group lists:** group talk groups (32 per list).
- **Channels:** a trunked channel on the system, with Follow all, or its talk group / RX group list; add it to a zone.

Then **Write to radio**: the editor backs the radio up first, writes, and checks the result. The console lets go of
the cable while the radio is read or written, and connects again after. In the console, right-clicking a call adds
its talk group to the codeplug.

## 3. Listen on the PC (optional)

Start `Open25Console.exe`, pick the cable's port and Connect. The window shows the radio's screen and keys; the
radio's audio plays on the PC. Calls are listed in the Calls panel and, with Record on, saved as WAV files.

The console keeps its settings, logs and recordings in the folder it runs from (or `OPEN25_HOME`). For talk group
and site names, put your own RadioReference exports in a `data` folder beside it: `trs_tg_<system id>.csv` and
`trs_sites_<system id>.csv`. For radio (unit) names, an optional `data/radio_ids.csv` with the header
`Radio Name,Radio ID`. None of these lists are shipped.

Phase 2 voice on the PC is not in this build: it needs a Phase 2 firmware build and the AMBE+2 decoder
(mbelib, which carries a patent notice). See `tools/p25p2` in the source.

## Source

Source, build instructions and the full change history are in the fork's `feature/p25-trunking` branch
({COMMIT}). The firmware was built by its `classic-trunk` GitHub workflow.
