<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

<p align="center">
  <img src="images/open25-logo.svg" width="180" alt="Open25 logo">
</p>

# Open25 trunking scanner for the Baofeng DM-32UV

This fork turns a Baofeng DM-32UV into a digital trunking scanner, with a Windows console to go with it. It continues
from [Open25-DM32 Classic](https://github.com/tylerwatt12/Open25-DM32), which its author has retired, and
[RadioFoundry](https://github.com/RadioFoundry/RadioFoundry). It is a personal fork, not an official release of either;
please don't send them bug reports about it.

**[Download the latest release](https://github.com/agillam69/Open25-DM32/releases/latest)**

## What it does

- **P25 trunking, Phase 1:** follows a system's control channel and plays the talk groups you choose.
- **P25 trunking, Phase 2 (experimental):** plays two-slot (TDMA) calls on the radio itself. Good on a strong signal; on
  a weak voice channel a call can break up or drop.
- **DMR Tier III trunking (experimental).**
- **Conventional FM, DMR, P25 and NXDN**, and scanning zones that mix them with trunked channels.
- **Windows console:** the radio's screen, keys and audio on the PC; every call listed with its talk group and caller;
  recording; and a codeplug editor that can download systems from RadioReference.

**New in dev53:** the firmware now builds on [RadioWorks](https://github.com/w2wfp/radioworks)
and adds screen styles, scan lists, GPS, air band AM receive, dual watch across zones, 64 channels per DMR trunked system
(was 8), skipping of steady interference while scanning, a scan activity log, quick jump keys, a boot picture,
Motorola-style tones and faster menus. The console and editor in this release need dev53 on the radio, and the zip
has both. The console now has a help file with screenshots (F1).

On trunked systems it only receives: registering, affiliating and calling are left out of the firmware. Encrypted calls
are skipped.

## Install

You need:

- a Baofeng **DM-32UV**, charged, and its **USB programming cable**
- a **Windows 10 or 11** PC
- Baofeng's stock firmware file **`DM32.01.01.049.bin`**, from Baofeng's website. The radio's voice codec is taken from it
  on your PC, and it is how you go back to stock. Keep it.

> Flashing can leave a radio unusable until it is flashed again. You do this at your own risk; there is no warranty.

1. Download the zip from the [latest release](https://github.com/agillam69/Open25-DM32/releases/latest) and unzip it.
2. Run `Open25Console.exe`. If Windows warns about an unknown publisher, choose **More info > Run anyway**.
3. Open **Console > Install or update firmware...**, choose **Baofeng's stock firmware: first install**, and pick the
   cable's COM port.
4. Choose your `DM32.01.01.049.bin`. The wizard checks it and builds the image.
5. Put the radio in update mode: switch it off, hold **PTT** and **SK1** (the side key just below PTT), and switch it on.
   The green LED lights and the screen stays dark. Let go.
6. Click **Write the firmware**. When the Open25 home screen appears, click **Check the radio**.
7. Pick the COM port and **Connect**. Then **Codeplug > Read from radio** to add your systems and channels: the radio
   starts empty. [RadioReference](#add-a-system-from-radioreference) can fill in most of it.

Guides, also in the zip:

- [Help](https://github.com/agillam69/Open25-DM32/blob/feature/p25-trunking/docs/help/HELP.md): the whole program with
  screenshots, also in the console under **Help > Help contents** (F1).
- [SETUP.md](https://github.com/agillam69/Open25-DM32/blob/feature/p25-trunking/tools/release/SETUP.md): programming a trunked system, scanning and recording.
- [RADIO-REFERENCE.md](https://github.com/agillam69/Open25-DM32/blob/feature/p25-trunking/tools/release/RADIO-REFERENCE.md): downloading a system with your RadioReference Premium
  account.
- [MMR-RMR.md](https://github.com/agillam69/Open25-DM32/blob/feature/p25-trunking/tools/release/MMR-RMR.md): adding Victoria's MMR and RMR networks.

**Updating:** the same menu, **Open25 already: update it**. Your codeplug is backed up and kept.

**Going back to stock:** flash `DM32.01.01.049.bin` with Baofeng's update tool. Your stock codeplug comes back as it was.

Only listen, and only transmit, where you are allowed to.

## Add a system from RadioReference

The codeplug editor can download a trunked system's talk groups and control channels, so you don't have to type them in.

You need a [RadioReference](https://www.radioreference.com/) account with a **Premium** subscription, and the system's
**id**: the number in its page address. For `radioreference.com/db/sid/7197` it is `7197`.

1. Connect the radio, then **Codeplug > Read from radio**.
2. On the **Talk groups** tab, click **Download from RadioReference...**
3. Enter the system id and your RadioReference user name and password. The password is never saved. If the window also
   asks for an application key, see the guide below.
4. For a P25 system, the editor asks whether to add it with every site's control channels. Say **Yes** for a small
   system. Say **No** if it has more than 64, because the radio only searches the first 64; add your local sites by hand.
5. Pick the talk groups you want, and say **Yes** to putting them in an RX group list. Encrypted ones are hidden.
6. Make a channel for the system ([SETUP.md](https://github.com/agillam69/Open25-DM32/blob/feature/p25-trunking/tools/release/SETUP.md), step 3), then **Write to radio**.

No download? Save the talk groups as a CSV file on the RadioReference website (also Premium) and use **Import
RadioReference CSV...** on the same tab.

The full guide is [RADIO-REFERENCE.md](https://github.com/agillam69/Open25-DM32/blob/feature/p25-trunking/tools/release/RADIO-REFERENCE.md). The data belongs to RadioReference and its contributors: keep it for
your own radio and don't republish it.

## Credits

Built from [Open25-DM32 Classic](https://github.com/tylerwatt12/Open25-DM32) by tylerwatt12 and
[RadioFoundry](https://github.com/RadioFoundry/RadioFoundry) by The RadioFoundry Authors and (since dev53)
[RadioWorks](https://github.com/w2wfp/radioworks) by W2WFP, with code from mbelib and
DSD / DSD-FME, FreeRTOS, newlib, and the Spleen and JetBrains Mono fonts. The console uses Python, Tk, pySerial, NumPy,
sounddevice and PortAudio. OP25, SDRTrunk and qdmr were references. The logo is Open25-DM32's.
[CREDITS.md](https://github.com/agillam69/Open25-DM32/blob/feature/p25-trunking/CREDITS.md) says what came from where,
and under which licence.

## Source

Development is on [`feature/p25-trunking`](https://github.com/agillam69/Open25-DM32/tree/feature/p25-trunking); its
`classic-trunk` workflow builds the firmware. See [BUILD.md](BUILD.md) and
[what runs on the radio and what needs the PC](RADIO-AND-CONSOLE.md).

## The original project's retirement notice

Kept as history. It is about upstream Open25-DM32 Classic, and is its author's statement, not this fork's.

Open25-DM32 Classic is no longer maintained. This repository is preserved as an archive of its published source, release history, issue reports and contributions.

RadioFoundry now provides the functionality that Classic was created to offer. I will be focusing my future development efforts on contributing to RadioFoundry upstream.

There are no further Classic firmware releases planned. Existing releases remain experimental and may contain unresolved bugs. Open pull requests and development changes should not be assumed to be included in downloadable firmware.

For continued firmware development, testing and contributions, see [RadioFoundry](https://github.com/RadioFoundry/RadioFoundry). Follow its current installation and compatibility guidance when changing firmware; Classic programming files and backups should not be assumed interchangeable.

Please submit bugs **reproduced on current RadioFoundry** firmware to that project. Feature proposals and pull requests should follow its [contribution guidelines](https://github.com/RadioFoundry/RadioFoundry/blob/main/docs/dev/contributing.md).

**Open25-DM32 Next may be released in the coming months.** I’m waiting for further development and stability improvements upstream before rebasing the Next code onto RadioFoundry and preparing a release. There is no firm release date.

Thank you to everyone who tested Classic, reported problems and contributed improvements.

## Historical reference

- [Classic r14 documentation](https://github.com/tylerwatt12/Open25-DM32/blob/classic-0.1.0-rc1-r14/README.md) — historical installation, programming, limitations and warnings.
- [Past releases](https://github.com/tylerwatt12/Open25-DM32/releases) — retained for reference; Classic is no longer maintained.
- [Source build documentation](BUILD.md) — archived source includes unreleased development changes.
- [License](LICENSE), [third-party licenses](LICENSES) and [notices](notices). From 2026-12-19 (after dev70), this
  fork's own work is under the PolyForm Noncommercial License 1.0.0: free for any noncommercial use, commercial use not
  allowed. The code it builds on keeps its own licence, mostly MIT. Releases up to dev70 stay MIT.

This repository contains Classic source only. Next source remains private.
