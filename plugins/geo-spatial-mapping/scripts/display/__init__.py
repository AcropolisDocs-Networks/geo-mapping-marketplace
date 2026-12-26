"""display: the display record's parts (5.27.0; docs/spec-fix-the-class-2026-12-24.md 5.1).

What a map shows is decided once and read by every drawer: the print sheet, the web page, the videos, an atlas page, a sheet's panel. Each
part is one small module that takes the plan and gives data back; it reads no file but the plugin's own and draws nothing.

    display.parties       who a source, a credit or a library entry names (library/publishers.yaml)
    display.credits       the credit ledger: one row a holder, with what is drawn from it
    display.visibility    which layers a surface shows, at its opening view and at closer zooms
    display.classes       which classes a layer has
    display.class_colours which colour each class takes, measured as the layer draws it
    display.layer_style   the symbol of a layer, from what the MapSpec asks and what the look gives
    display.symbols       what each mark looks like on a sheet and on a page
    display.roads         the widths of streets by road group, at the map's scale
    display.casing        the edge that keeps a point or a line apart from what it lies on
    display.edges         how wide the edge of an area is, from how wide the area is drawn
    display.order         which layer lies on which
    display.clusters      which points a page gathers into numbered circles
    display.key           the key of a surface, from the marks and the classes
    display.shared        one set of classes for several pictures of one measure
    display.drawn         what a finished drawing holds, read back from its SVG
    display.record        the parts of each surface together, as the job's display.json (`gmap.py show display` prints it in words)
"""
from __future__ import annotations

DISPLAY_VERSION = 1
