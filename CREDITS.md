<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Credits

This fork is built from other people's work. Each project keeps its own copyright and licence; the texts are in
[`LICENSES/`](LICENSES) and [`notices/`](notices). See also [`LICENSE`](LICENSE), [`AUTHORS`](AUTHORS) and
[`CONTRIBUTORS`](CONTRIBUTORS). None of these projects endorses or supports this fork.

This fork's own work is under the PolyForm Noncommercial License 1.0.0 from 2026-12-19 on (releases up to dev70 stay
MIT). The projects below keep their own licences; see [`LICENSE`](LICENSE).

## Built from

| Project | What this fork takes from it | Licence |
|---|---|---|
| [Open25-DM32 Classic](https://github.com/tylerwatt12/Open25-DM32) by tylerwatt12 | The project this repository is forked from: the Classic firmware for the DM-32UV, its P25 work, and the Open25 logo (also the console's icon) | MIT |
| [RadioFoundry](https://github.com/RadioFoundry/RadioFoundry) by The RadioFoundry Authors, maintained by Spencer Fowler N4NQV and Alan Barrow KM4BA | The firmware Classic is an overlay on: the core, the DM-32UV board support, the modem driver, the DMR, P25 and NXDN stacks; and the PC tools (debug link, codeplug transfer, flasher) | MIT |
| [RadioWorks](https://github.com/w2wfp/radioworks) by W2WFP | The RadioFoundry edition the firmware is built on since dev53 (v1.4.0): screen styles, scan lists, audio options. Copyright (c) 2026 W2WFP RadioWorks; see [its notice](notices/RadioWorks-NOTICE.md) | MIT |
| [RadioFoundry Down Under](https://github.com/penguinzephyr/RadioFoundryDownUnder) by penguinzephyr | The Custom Tools menu: P25 Site Finder, SmartScan and the POCSAG pager receiver (`core/p25/p25_discovery.*`, `core/pocsag/*`, `tools/pager_aliases.py`, `tools/pocsag_*`). Its Pager TX is not enabled in this build | MIT |
| [mbelib](https://github.com/szechyjs/mbelib) | The full-rate voice decoder's dequantizer and tables, ported to integers (`core/mbe`) | ISC |
| DSD, as carried by [DSD-FME](https://github.com/lwvmobile/dsd-fme) | A table in the upstream DMR code (`core/dmr/dmrPrivacy.c`) | ISC |
| [FreeRTOS](https://www.freertos.org/) | The real-time kernel | MIT |
| [newlib](https://sourceware.org/newlib/) | The C library | `notices/newlib-COPYING.NEWLIB.txt` |
| [Spleen](https://github.com/fcambus/spleen) by Frederic Cambus | Screen font | BSD-2-Clause |
| [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) | Screen font | OFL-1.1 |

## The Windows console

[Python](https://www.python.org/) (PSF) with Tk, [pyserial](https://github.com/pyserial/pyserial) (BSD-3-Clause),
[NumPy](https://numpy.org/) (BSD-3-Clause), [sounddevice](https://github.com/spatialaudio/python-sounddevice) (MIT) with
[PortAudio](https://www.portaudio.com/) (MIT), packaged by [PyInstaller](https://pyinstaller.org/) (GPL-2.0 with its
bootloader exception). Their licence texts are in the download's `LICENSES/` folder.

## Referred to, not copied

- [OP25](https://github.com/boatbod/op25) and [SDRTrunk](https://github.com/DSheirer/sdrtrunk): how Motorola's P25
  control channel messages are laid out.
- [qdmr](https://dm3mat.darc.de/qdmr/) by DM3MAT: the codeplug protocol and layout the radio stays compatible with.

## Not included

- **The radio's voice codec** is in Baofeng's own firmware. The installer takes it from your copy of that file, on your
  PC. It is not in this source or in any download.
- **[RadioReference](https://www.radioreference.com/) data** is downloaded with your own account. None is included.
