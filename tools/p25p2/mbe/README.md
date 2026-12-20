<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# The PC's AMBE+2 decoder

`tools/p25p2/ambe.py` plays Phase 2 voice on the PC through [mbelib](https://github.com/szechyjs/mbelib)
(ISC licence), built with the shim `p2mbe.c` into one library. mbelib is fetched at build time, pinned to v1.3.0
(`e2d84c12b41419b5a051d16b39e4510b4b552065`), and never committed here. Nothing of it goes into the radio's firmware.

mbelib's README carries a patent notice: AMBE+2 may be covered by patents in your country. Check before use.

The easy way: the `p25p2-mbe` workflow (Actions tab, or any push touching `tools/p25p2`) builds `p2mbe.dll`
(Windows x64) and `libp2mbe.so` (Linux), tests them, and uploads them as the artifact `p25p2-mbe`. Put the file
for your system next to `ambe.py`.

By hand, with gcc (MinGW-w64 on Windows):

```sh
git clone https://github.com/szechyjs/mbelib && git -C mbelib checkout e2d84c12b41419b5a051d16b39e4510b4b552065
gcc -O2 -shared -o p2mbe.dll -Imbelib tools/p25p2/mbe/p2mbe.c mbelib/mbelib.c mbelib/ecc.c \
    mbelib/ambe3600x2450.c mbelib/ambe3600x2400.c mbelib/imbe7200x4400.c mbelib/imbe7100x4400.c -lm
```

(`-fPIC` and `libp2mbe.so` on Linux.)
