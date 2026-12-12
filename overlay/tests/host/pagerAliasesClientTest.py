#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 The RadioFoundry Authors
"""Alias CSV and journaled replacement through the simulated fast CPS link."""
import csv
import pathlib
import shlex
import subprocess
import sys
import tempfile
from unittest.mock import patch

HERE = pathlib.Path(__file__).resolve().parent
TOOLS = HERE.parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import pager_aliases as pa  # noqa: E402


def main():
    with (TOOLS / "pager_aliases.example.csv").open(newline="", encoding="utf-8") as f:
        assert list(csv.reader(f, strict=True)) == [pa.HEADER]
    rows = [(i, "A" * 15, "B" * 15) for i in range(100)]
    assert pa.decode_bank(pa.encode_bank(rows[::-1], 1)) == (1, rows)
    for bad in [[(1, "", "")], [(2097152, "A", "")], [(1, "A", ""), (1, "B", "")]]:
        try:
            pa.encode_bank(bad, 1)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid aliases accepted")
    with tempfile.TemporaryDirectory() as temp:
        path = pathlib.Path(temp)
        sim, dump = str(HERE / "cpsSim"), str(path / "flash.bin")
        subprocess.run([sim, "--populate", "--dump", dump], stdin=subprocess.DEVNULL, check=True)
        before = bytearray(pathlib.Path(dump).read_bytes())
        # Model the nonblank factory sentinel immediately after the relocated banks.
        before[0xEFF000:0xF00000] = bytes(range(256)) * 16
        pathlib.Path(dump).write_bytes(before)
        command = " ".join(map(shlex.quote, [sim, "--image", dump, "--dump", dump]))
        src, dst = path / "in.csv", path / "out.csv"
        with src.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(pa.HEADER)
            w.writerows([(f"{i:07d}", "A" * 15, "B" * 15) for i in range(2000)])
        # Firmware without the dedicated banks must not fall back to settings.
        class OldLink:
            def info(self):
                return {}
            def close(self):
                pass

        for args in (["import", str(src)], ["export", str(dst)]):
            with patch.object(pa, "open_link", return_value=OldLink()), patch.object(sys, "argv", ["pager_aliases.py", *args]):
                assert pa.main() == 1
        class OldDm32Link(OldLink):
            def info(self):
                return {"base": 0x700000, "pager_alias_addr": 0x8DC000,
                        "pager_alias_bank": pa.BANK_SIZE}

        with patch.object(pa, "open_link", return_value=OldDm32Link()), patch.object(sys, "argv", ["pager_aliases.py", "import", str(src)]):
            assert pa.main() == 1
        # The sector beyond the relocated reservation is not a fast-link block.
        link = pa.open_link(None, command)
        try:
            link.begin(pa.MODE_DIRECT)
            try:
                link.write_block(0xEFF000, b"\xff" * pa.SECTOR, tries=1)
            except pa.FastError:
                pass
            else:
                raise AssertionError("sentinel write accepted")
            finally:
                link.abort()
        finally:
            link.close()
        assert not dst.exists()
        invoked = [sys.executable, str(TOOLS / "pager_aliases.py"), "--exec", command]
        subprocess.run(invoked + ["import", str(src)], check=True)
        subprocess.run(invoked + ["export", str(dst)], check=True)
        assert src.read_bytes() == dst.read_bytes()
        after = pathlib.Path(dump).read_bytes()
        lo, hi = 0xE000, 0xF000
        # The journal may also change, so check the existing codeplug regions and ID database.
        assert before[:lo] == after[:lo]
        assert before[0x20000:0xD0000] == after[0x20000:0xD0000]
        assert before[lo:hi] == after[lo:hi]
        banks = [after[0xEDB000:0xEED000], after[0xEED000:0xEFF000]]
        gen, active, records = pa.active_bank(banks)
        assert gen == 1 and active == 0 and len(records) == 2000
        # Interrupted replacement leaves the committed bank readable.
        interrupted = bytearray(after)
        interrupted[0xEED000:0xEED000+pa.BANK_SIZE] = pa.encode_bank(rows, 2)
        interrupted[0xEED000:0xEED004] = pa.PENDING_MAGIC
        pathlib.Path(dump).write_bytes(interrupted)
        subprocess.run(invoked + ["export", str(dst)], check=True)
        assert src.read_bytes() == dst.read_bytes()
        # Write a full list into the second bank, including its last sector.
        subprocess.run(invoked + ["import", str(src)], check=True)
        second = pathlib.Path(dump).read_bytes()
        assert pa.active_bank([second[0xEDB000:0xEED000], second[0xEED000:0xEFF000]])[0:2] == (2, 1)
        assert second[0xEFF000:0xF00000] == before[0xEFF000:0xF00000]
        # A deliberately empty list remains authoritative.
        src.write_text("RIC,Agency,Alias\n")
        subprocess.run(invoked + ["import", str(src)], check=True)
        subprocess.run(invoked + ["export", str(dst)], check=True)
        assert dst.read_text() == src.read_text()
        final = pathlib.Path(dump).read_bytes()
        assert final[0xEFF000:0xF00000] == before[0xEFF000:0xF00000]
        assert after[0xEFF000:0xF00000] == before[0xEFF000:0xF00000]
        assert pa.active_bank([final[0xEDB000:0xEED000], final[0xEED000:0xEFF000]]) == (3, 0, [])
    print("pagerAliasesClientTest: passed")


if __name__ == "__main__":
    main()
