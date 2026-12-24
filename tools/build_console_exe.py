#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""Build the radio console as one Windows program, Open25Console.exe (PyInstaller).

    python tools/build_console_exe.py [--out C:/o25/dist] [--rfoundry-tools C:/o25/upstream-rw/tools]

Bundled: the console, RadioFoundry's rfoundry_debug.py (the debug link), pyserial, numpy, sounddevice, and the Phase 2
decoder (tools/p25p2: p2pc.py, p2model.py, ambe.py, and p2mbe.dll when it has been built there). Not bundled: the
talk group lists and radio names (data/), logs, recordings and settings: the exe uses OPEN25_HOME, else C:/o25 when it
exists, else its own folder. --rr-key-file puts RadioReference's application key for this program in the exe,
scrambled (that hides it from a casual look, not from someone determined). The key is never in the source: keep its
file outside the repository. Run "Open25Console.exe --selftest" to check the parts load (logs/selftest.txt).
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="C:/o25/dist")
    ap.add_argument("--work", default="C:/o25/build-exe")
    ap.add_argument("--rfoundry-tools", default="C:/o25/upstream-rw/tools")
    ap.add_argument("--no-p2mbe", action="store_true",
                    help="leave p2mbe.dll (mbelib, AMBE+2) out, as for a public download: see tools/p25p2/mbe")
    ap.add_argument("--rr-key-file", type=Path, help="a text file with the RadioReference application key")
    a = ap.parse_args()
    gen = Path(a.work) / "gen"
    gen.mkdir(parents=True, exist_ok=True)
    builtin = gen / "rr_builtin.py"
    builtin.unlink(missing_ok=True)
    if a.rr_key_file:
        key = a.rr_key_file.read_text(encoding="utf-8-sig").strip().encode()
        if not key or len(key.split()) != 1:
            sys.exit("the RadioReference key file must hold one key and nothing else")
        pad = os.urandom(len(key))
        builtin.write_text(f"A = {pad!r}\nB = {bytes(x ^ y for x, y in zip(key, pad))!r}\n", encoding="utf-8")
    p2 = HERE / "p25p2"
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed", "--name", "Open25Console",
           "--icon", str(HERE.parent / "images" / "open25.ico"),
           "--add-data", f"{HERE.parent / 'images' / 'open25.ico'};.",
           # the rfoundry package (tools/rfoundry/rfoundry) first: tools/rfoundry alone would shadow it
           "--paths", str(Path(a.rfoundry_tools) / "rfoundry"), "--hidden-import", "rfoundry.boards",
           "--hidden-import", "rfoundry.protect",
           "--paths", a.rfoundry_tools, "--hidden-import", "rfoundry_debug",
           # the codeplug editor (Codeplug menu) and RadioFoundry's cps_client, which it runs in this process
           "--paths", str(HERE), "--hidden-import", "codeplug_editor", "--hidden-import", "cpmodel",
           "--hidden-import", "cps_client",
           # dev25: the firmware wizard (Console > Install or update firmware): RadioFoundry's flasher (the whole
           # rfoundry package and its codec maps), the bootloader route (serial_loader) and the codec merge
           "--hidden-import", "flash_wizard", "--hidden-import", "serial_loader", "--hidden-import", "hrc7000_codec",
           "--hidden-import", "rr_client", "--hidden-import", "voice_pack",
           # Help > Help contents (F1): the help page and its pictures (tools/help_open.py, docs/help)
           "--hidden-import", "help_open", "--add-data", f"{HERE.parent / 'docs' / 'help' / 'index.html'};help",
           "--add-data", f"{HERE.parent / 'docs' / 'help' / 'images'};help/images",
           # imports and the unit ID database (the codeplug editor)
           "--hidden-import", "open25_csv", "--hidden-import", "import_proscan", "--hidden-import", "cps_fast",
           "--hidden-import", "iddb_write", "--hidden-import", "iddb_read",
           "--collect-submodules", "rfoundry",
           # rfoundry_debug decodes screenshots with stub/stubtool.py's LZ4, imported when first needed
           "--paths", str(Path(a.rfoundry_tools).parent / "stub"), "--hidden-import", "stubtool", "--collect-data", "rfoundry",
           "--hidden-import", "serial.tools.list_ports", "--hidden-import", "sounddevice", "--hidden-import", "numpy",
           "--distpath", a.out, "--workpath", a.work, "--specpath", a.work]
    if a.rr_key_file:
        cmd += ["--paths", str(gen), "--hidden-import", "rr_builtin"]
    for f in ("p2pc.py", "p2model.py", "ambe.py"):
        cmd += ["--add-data", f"{p2 / f};p25p2"]
    dll = p2 / "p2mbe.dll"
    if a.no_p2mbe:
        print("note: p2mbe.dll left out (--no-p2mbe): the exe has no Phase 2 voice")
    elif dll.is_file():
        cmd += ["--add-binary", f"{dll};p25p2"]
    else:
        print("note: tools/p25p2/p2mbe.dll is not built: the exe will have no Phase 2 voice")
    cmd.append(str(HERE / "radio_console.py"))
    sys.exit(subprocess.call(cmd))


if __name__ == "__main__":
    main()
