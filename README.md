<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

<p align="center">
  <img src="images/open25-logo.svg" width="180" alt="Open25 logo">
</p>

# Open25-DM32 Classic — Retired

> **Fork note — `feature/p25-trunking`:** this branch turns on P25 Phase 1 trunking in the Classic build
> (`CONFIG_P25_TRUNK=y`). The radio hunts for a system's control channel, holds it, and follows voice grants for the
> channel's talk group (or every group with "follow all"), returning to the control channel when the call ends.
> It is **receive only**: the trunked transmit side (registration, affiliation, voice requests) is compiled out by
> the new `CONFIG_P25_TRUNK_TX ?= n` switch, so PTT on a trunked channel says "RX only". Only build with
> `CONFIG_P25_TRUNK_TX=y` for a system you are authorized to use. Phase 2 (TDMA) voice channels are not supported.
> Development builds use `tools/build_release.py --unpinned`; see `.github/workflows/classic-trunk.yml`.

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
- [License](LICENSE), [third-party licenses](LICENSES) and [notices](notices).

This repository contains Classic source only. Next source remains private.
