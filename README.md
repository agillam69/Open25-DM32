<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

<p align="center">
  <img src="images/open25-logo.svg" width="180" alt="Open25 logo">
</p>

# Open25 Radio and Console — Personal Development

This personal fork continues receive-only P25 trunking and Windows console development based on Open25-DM32 Classic
and RadioFoundry. It is not an official release of either project. The upstream Classic retirement notice is retained
below as historical context; it does not describe the development status of this personal fork.

**Current status:** Phase 1 audio has been heard working on the radio and PC. Console layout and screen-refresh
problems remain open following user testing. Recording, diagnostics, encryption metadata, and a programmed-channel
selector are implemented, but the complete application is not release-qualified. Phase 2 is not integrated into the
console. There is no packaged Windows executable yet.

- [Development progress, limitations, verification, and handover](PROGRESS.md)
- [Radio features versus PC-only features](RADIO-AND-CONSOLE.md)
- [Source preparation, firmware builds, and console tests](BUILD.md)

The Classic development profile enables `CONFIG_P25_TRUNK=y` and keeps `CONFIG_P25_TRUNK_TX=n`: no trunked
registration, affiliation, or voice requests. Monitoring a talkgroup must retain control-channel and voice-grant
following; the console's frequency sweep is not a talkgroup selector. Do not flash firmware or write a codeplug
without the radio owner's explicit approval.

Development firmware builds use `tools/build_release.py --unpinned`; see `.github/workflows/classic-trunk.yml`.
No firmware rebuild or flash was performed during the console work documented in `PROGRESS.md`.

## Inherited upstream Classic retirement notice

The following notice concerns the original upstream Classic project. References to future upstream development and
private Next source are the upstream author's statements, not claims about this fork.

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
