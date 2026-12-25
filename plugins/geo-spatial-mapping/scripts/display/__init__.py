"""display: the display record's parts (5.27.0; docs/spec-fix-the-class-2026-12-24.md 5.1).

What a map shows is decided once and read by every drawer: the print sheet, the web page, the videos, an atlas page, a sheet's panel. Each
part is one small module that takes the plan and gives data back; it reads no file but the plugin's own and draws nothing.

    display.parties       who a source, a credit or a library entry names (library/publishers.yaml)
    display.credits       the credit ledger: one row a holder, with what is drawn from it
    display.visibility    which layers a surface shows, at its opening view and at closer zooms
    display.record        the parts of each surface together, as the job's display.json (`gmap.py show display` prints it in words)
"""
from __future__ import annotations

DISPLAY_VERSION = 1
