# W2WFP RadioWorks — firmware and CPS for the Baofeng DM-32UV

**W2WFP RadioWorks** is a modified edition of **RadioFoundry** (https://radiofoundry.org,
https://github.com/radiofoundry/radiofoundry), open firmware and a Codeplug Editor for DMR radios. It changes the
radio and its programming software to work the way a Kenwood KPG-D1/D3 personality-mode fleet does.

It is not affiliated with or endorsed by the RadioFoundry project, Baofeng or JVCKENWOOD. "KPG" and "Kenwood" are used
only to describe the workflow it follows.

## Licenses

- **RadioFoundry:** Copyright (c) 2026 The RadioFoundry Authors. MIT License: see `LICENSE`. Its authors are listed in
  `AUTHORS` and `CONTRIBUTORS`; third-party code it includes (FreeRTOS, TinyUSB, ST's and Arm's drivers) is listed in
  `LICENSES/` and `platform/*/THIRD_PARTY` with each license.
- **The W2WFP RadioWorks changes:** Copyright (c) 2026 W2WFP RadioWorks. Released under the same MIT License.
  They are described in `docs/spec/w2wfp.md`.
- **W2WFP RadioWorks CPS** (the Windows program) is built with Electron (MIT License), which includes Chromium and its
  licenses (see the program's `LICENSES.chromium.html`).

## Voice codec

The radio's AMBE voice codec is not part of this software and is never distributed with it. The flasher takes it
from the radio's own stock firmware file, on your computer, as RadioFoundry's does.

## Regulatory

Firmware changes are your responsibility to operate within your license. Scramblers and encryption are not permitted
on amateur frequencies. Equipment authorization for business or public-safety services may not cover modified firmware:
check before using it there.
