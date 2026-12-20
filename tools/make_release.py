#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""Assemble a public download: firmware, the console exe (with the codeplug editor), docs and licences, zipped.

    python tools/make_release.py --firmware path/to/rfoundry_dm32.bin [--out C:/o25/release]

The folder is release/open25-dm32-trunk-<version>/ beside its .zip. Only files of this repository and the CI-built
firmware go in: no codeplug, talk group or radio ID lists, recordings, logs, settings, and not the Phase 2 AMBE+2
decoder (p2mbe.dll). The version is read from the firmware image; the build refuses a firmware whose version is not
the one in overlay/tools/build_classic.py.
"""
import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# Names that must never be in a public package
FORBIDDEN = re.compile(r"(radio_ids|trs_tg_|trs_sites_|console_settings|calls\.csv|\.wav$|p2mbe|codeplug.*\.bin$|"
                       r"backup|recordings|logs|radioreference|dfes)", re.I)


def fw_version(fw: Path) -> str:
    m = re.search(rb"open25-classic-[0-9A-Za-z.\-]+", fw.read_bytes())
    if not m:
        sys.exit(f"{fw}: no open25-classic version string in it")
    return m.group().decode()


def console_licences(out):
    """The licence texts of what the exe bundles: Python (with Tcl/Tk), NumPy, sounddevice, PyInstaller (pyserial and
    PortAudio come without one: theirs are in LICENSES/)"""
    from importlib import metadata
    out.mkdir(parents=True)
    shutil.copy2(Path(sys.base_prefix) / "LICENSE.txt", out / "Python-LICENSE.txt")
    for pkg in ("numpy", "sounddevice", "cffi", "pycparser", "pyinstaller"):
        d = metadata.distribution(pkg)
        texts = [f for f in d.files or [] if re.search(r"licen[sc]e|copying", f.name, re.I) and ".dist-info" in str(f)]
        for i, f in enumerate(texts):
            shutil.copy2(d.locate_file(f), out / f"{pkg}-{d.version}-LICENSE{i or ''}.txt")
        if not texts:
            print(f"note: {pkg} {d.version} ships no licence file")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--firmware", required=True, type=Path)
    ap.add_argument("--out", default="C:/o25/release", type=Path)
    ap.add_argument("--rfoundry-tools", default="C:/o25/upstream-rw/tools")
    ap.add_argument("--exe", type=Path, help="an Open25Console.exe already built with --no-p2mbe (else built now)")
    ap.add_argument("--rev", default="", help="a later package of the same firmware: 2 makes ...-dev35-r2")
    ap.add_argument("--rr-key-file", type=Path, help="passed to build_console_exe.py")
    a = ap.parse_args()

    ver = fw_version(a.firmware)
    want = re.search(r"open25-classic-[0-9A-Za-z.\-]+", (ROOT / "overlay/tools/build_classic.py").read_text())
    if not want or want.group() != ver:
        sys.exit(f"firmware is {ver}, the source says {want.group() if want else '?'}")
    short = ver.split("-")[-1]                       # dev19
    name = f"open25-dm32-trunk-{short}" + (f"-r{a.rev}" if a.rev else "")
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                            text=True).stdout.strip()
    dest = a.out / name
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "firmware").mkdir(parents=True)

    shutil.copy2(a.firmware, dest / "firmware" / "rfoundry_dm32.bin")
    exe = a.exe
    if exe is None:
        work = a.out / "_exe"
        subprocess.check_call([sys.executable, str(HERE / "build_console_exe.py"), "--no-p2mbe", "--out", str(work),
                               "--work", str(a.out / "_exe-build"), "--rfoundry-tools", a.rfoundry_tools] +
                              (["--rr-key-file", str(a.rr_key_file)] if a.rr_key_file else []))
        exe = work / "Open25Console.exe"
    shutil.copy2(exe, dest / "Open25Console.exe")
    shutil.copy2(ROOT / "RADIO-AND-CONSOLE.md", dest / "FEATURES.md")
    shutil.copy2(ROOT / "LICENSE", dest / "LICENSE")
    for f in ("CREDITS.md", "AUTHORS", "CONTRIBUTORS"):
        shutil.copy2(ROOT / f, dest / f)
    shutil.copytree(ROOT / "LICENSES", dest / "LICENSES")
    console_licences(dest / "LICENSES" / "console")
    shutil.copytree(ROOT / "notices", dest / "notices")
    readme = (HERE / "release" / "README.md").read_text(encoding="utf-8")
    (dest / "README.md").write_text(readme.replace("{VERSION}", ver).replace("{COMMIT}", f"commit {commit}"),
                                    encoding="utf-8", newline="\n")
    setup = (HERE / "release" / "SETUP.md").read_text(encoding="utf-8")
    (dest / "SETUP.md").write_text(setup.replace("{VERSION}", ver), encoding="utf-8", newline="\n")

    # the help (also inside the exe: Help > Help contents, F1)
    shutil.copytree(ROOT / "docs" / "help", dest / "help")
    for f in ("MMR-RMR.md", "RADIO-REFERENCE.md"):
        shutil.copy2(HERE / "release" / f, dest / f)

    files = sorted(p for p in dest.rglob("*") if p.is_file())
    bad = [p for p in files if FORBIDDEN.search(p.relative_to(dest).as_posix())]
    if bad:
        sys.exit("refusing, private or unlicensed files: " + ", ".join(str(p) for p in bad))
    sums = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(dest).as_posix()}\n" for p in files)
    (dest / "SHA256SUMS.txt").write_text(sums, encoding="utf-8", newline="\n")

    z = a.out / f"{name}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(dest.rglob("*")):
            if p.is_file():
                zf.write(p, f"{name}/{p.relative_to(dest).as_posix()}")
    print(f"{dest}\n{z}  ({z.stat().st_size // 1024} KB)  sha256 {hashlib.sha256(z.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
