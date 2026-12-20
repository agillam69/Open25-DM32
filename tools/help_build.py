#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""docs/help/HELP.md made into docs/help/index.html, the page Help > Help contents opens (F1). Run after editing
HELP.md; needs the markdown package (pip install markdown), at build time only.

    python tools/help_build.py
"""
from pathlib import Path

import markdown

HELP = Path(__file__).resolve().parent.parent / "docs" / "help"

STYLE = """
body { font: 15px/1.55 "Segoe UI", system-ui, sans-serif; color: #1d1d1f; background: #fafafa; margin: 0; }
main { max-width: 980px; margin: 0 auto; padding: 24px 32px 64px; background: #fff; }
h1 { font-size: 28px; border-bottom: 3px solid #1aa6a6; padding-bottom: 8px; }
h2 { font-size: 22px; margin-top: 40px; border-bottom: 1px solid #ddd; padding-bottom: 4px; }
h3 { font-size: 17px; margin-top: 28px; }
img { max-width: 100%; border: 1px solid #ccc; border-radius: 4px; margin: 8px 8px 8px 0; vertical-align: top;
      box-shadow: 0 1px 4px rgba(0,0,0,.12); }
table { border-collapse: collapse; margin: 12px 0; width: 100%; }
th, td { border: 1px solid #ddd; padding: 6px 10px; text-align: left; vertical-align: top; }
th { background: #eef7f7; }
code { background: #f1f1f1; padding: 1px 4px; border-radius: 3px; font-size: 13px; }
blockquote { margin: 12px 0; padding: 8px 14px; background: #fff7e6; border-left: 4px solid #f0a020; }
a { color: #0b7a7a; }
img[src*="radio-"] { width: 220px; }
hr { border: 0; border-top: 1px solid #ddd; margin: 24px 0; }
"""


def main():
    md = (HELP / "HELP.md").read_text(encoding="utf-8")
    body = markdown.markdown(md, extensions=["tables", "toc", "sane_lists"])
    title = "Open25 help"
    html = (f'<!DOCTYPE html>\n<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->\n<!-- made by tools/help_build.py from HELP.md:'
            f' edit that -->\n<html lang="en"><head><meta charset="utf-8"><title>{title}</title>'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><style>{STYLE}</style></head>'
            f'<body><main>\n{body}\n</main></body></html>\n')
    (HELP / "index.html").write_text(html, encoding="utf-8", newline="\n")
    print(HELP / "index.html", len(html) // 1024, "KB")


if __name__ == "__main__":
    main()
