# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""Help > Help contents and F1: docs/help/index.html (made by tools/help_build.py from HELP.md) in the web browser. The
exe carries it (build_console_exe.py) and copies it beside its data folder first, so the page and its pictures stay
there after the console closes."""
import shutil
import sys
import webbrowser
from pathlib import Path


def help_dir(home=None):
    """The folder holding index.html: the source's docs/help, or for the exe a copy in home/help"""
    if getattr(sys, "frozen", False):
        src = Path(getattr(sys, "_MEIPASS", ".")) / "help"
        # the console's data folder (radio_console.home()): C:/o25 when it exists, else beside the exe
        base = Path("C:/o25") if Path("C:/o25").is_dir() else Path(sys.executable).resolve().parent
        dst = Path(home or base) / "help"
        try:
            shutil.copytree(src, dst, dirs_exist_ok=True)
            return dst
        except OSError:
            return src
    return Path(__file__).resolve().parent.parent / "docs" / "help"


def open_help(home=None, section=""):
    """Open the help page (at section, an anchor such as '6-the-codeplug-editor'); False when it isn't there"""
    page = help_dir(home) / "index.html"
    if not page.is_file():
        return False
    webbrowser.open(page.resolve().as_uri() + (f"#{section}" if section else ""))
    return True
