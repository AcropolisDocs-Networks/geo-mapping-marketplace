#!/usr/bin/env python3
"""raster_groups: a categorical raster's classes merged into groups, and how a raster is told apart from a choropleth (5.22.0, run day 7, item 19).

raster.groups (a categorical raster with more classes than the brand has colours):

    raster:
      ramp: categorical
      groups:
      - {label: Trees and shrubs, classes: [10, 20, 95]}        # class values, or the class names the entry or raster.labels give
      - {label: Crops and grass, classes: [Cropland, Grassland]}
      - {label: Built-up, classes: [50]}
      - {label: Water, classes: [80, 90]}
      - {label: Other, classes: rest}                          # every class no other group names (optional)

Each group is one class of the map, in the order given, coloured from the brand's categorical colours; a class no group names keeps its own
class (after the groups) unless a group takes `rest`. ESA WorldCover round Lagos has 9 classes and the brand 8 colours: the publisher's colours
were the only way to draw it; grouped, it stays in the brand. The methods note lists what went into each group.

A raster and a choropleth on one page: shares_ramp_with_choropleth says when a sequential raster sits beside a classed polygon layer on the
sequential ramp, and other_hue_ramp gives the brand's other hue (the far arm of its diverging ramp) for the raster. stretch_for picks a
logarithmic stretch for a strongly skewed count on a page (raster.stretch: auto | linear | log).
"""
from __future__ import annotations

import numpy as np

SKEW_RATIO = 10.0          # auto stretch: log when the 98th percentile is at least this many times the median (a population count)


class RasterGroupsError(ValueError):
    pass


def _num(v):
    f = float(v)
    return int(f) if f.is_integer() else f


def apply(a, groups: list, own: dict | None = None, labels: dict | None = None) -> tuple:
    """The masked array with each cell's class replaced by its group's number (1, 2, ...; classes no group names follow the groups), the
    labels of the new classes {"1": label, ...} and notes. A class named by value or by its name (the entry's legend, or raster.labels)."""
    if not isinstance(groups, list) or not groups:
        raise RasterGroupsError("raster.groups is a list of {label, classes: [values or class names]}")
    a = np.ma.asarray(a)
    vals = [float(v) for v in np.unique(a.compressed())]
    names = {float(k): str(v.get("label")) for k, v in (own or {}).items() if isinstance(v, dict) and v.get("label")}
    for k, v in (labels or {}).items():
        try:
            names[float(k)] = str(v)
        except (TypeError, ValueError):
            continue
    by_name = {}
    for v, n in names.items():
        by_name.setdefault(n.casefold(), v)
    out = np.ma.array(np.zeros(a.shape, dtype=float), mask=np.ma.getmaskarray(a).copy())
    data = np.ma.filled(a, np.nan)
    used: dict = {}
    glabels: dict = {}
    notes: list[str] = []
    rest_k = None
    k = 0
    for g in groups:
        if not isinstance(g, dict) or not g.get("label"):
            raise RasterGroupsError("each raster.groups item is {label, classes: [...]}")
        k += 1
        glabels[str(k)] = str(g["label"])
        cl = g.get("classes")
        if isinstance(cl, str) and cl.lower() == "rest":
            if rest_k is not None:
                raise RasterGroupsError("only one raster.groups item takes classes: rest")
            rest_k = k
            continue
        members = []
        for c in cl or []:
            v = None
            try:
                v = float(c)
            except (TypeError, ValueError):
                v = by_name.get(str(c).casefold())
            if v is None or v not in vals:
                notes.append(f"raster.groups '{g['label']}': no class '{c}' in this window")
                continue
            if v in used:
                raise RasterGroupsError(f"class {c} is in two groups ('{used[v]}' and '{g['label']}')")
            used[v] = str(g["label"])
            members.append(v)
            out[data == v] = k
        if members:
            notes.append(f"raster.groups '{g['label']}': " + ", ".join(names.get(v, str(_num(v))) for v in members))
    left = [v for v in vals if v not in used]
    if rest_k is not None:
        for v in left:
            out[data == v] = rest_k
        if left:
            notes.append(f"raster.groups '{glabels[str(rest_k)]}': the rest (" + ", ".join(names.get(v, str(_num(v))) for v in left) + ")")
    else:
        for v in left:                                    # a class no group names stays a class of its own, after the groups
            k += 1
            glabels[str(k)] = names.get(v, str(_num(v)))
            out[data == v] = k
    present = {float(x) for x in np.unique(out.compressed())}
    empty = [lab for kk, lab in glabels.items() if float(kk) not in present]
    if empty:
        notes.append("raster.groups: " + ", ".join(f"'{x}'" for x in empty) + " hold no cell in this window and are not in the legend")
    return out, {kk: lab for kk, lab in glabels.items() if float(kk) in present}, notes


# ------------------------------------------------------------------------------------------------ a raster beside a choropleth (page)
def shares_ramp_with_choropleth(plan, raster_layer) -> bool:
    """Whether a polygon layer of the map is coloured on the sequential ramp (a classed choropleth) beside this raster."""
    for l in getattr(plan, "layers", []) or []:
        if l is raster_layer or getattr(l, "kind", None) != "polygon" or getattr(l, "role", None) in ("context", "labels"):
            continue
        spec = getattr(l, "spec", None) or {}
        cls = spec.get("classification") or {}
        if not (cls.get("field") or spec.get("role") == "choropleth" or getattr(l, "role", None) == "choropleth"):
            continue
        pal = str(cls.get("palette") or cls.get("scheme") or "").lower()
        if "diverging" in pal or cls.get("midpoint") is not None or str(cls.get("method") or "").lower() == "categorical":
            continue
        return True
    return False


def _rgb(h: str) -> tuple:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def other_hue_ramp(t: dict) -> list[str] | None:
    """The arm of the brand's diverging ramp whose dark end is farthest from the sequential ramp's dark end, light to dark (its middle first).
    None when the brand has no diverging ramp of at least three steps."""
    div = list(t.get("diverging_ramp") or [])
    seq = list(t.get("sequential_ramp") or [])
    if len(div) < 3 or not seq:
        return None
    m = len(div) // 2
    low_arm = div[:m + 1][::-1]                # middle to the low end
    high_arm = div[m:]                         # middle to the high end
    s_end = np.array(_rgb(seq[-1]), float)
    d_low = float(np.linalg.norm(np.array(_rgb(low_arm[-1]), float) - s_end))
    d_high = float(np.linalg.norm(np.array(_rgb(high_arm[-1]), float) - s_end))
    arm = low_arm if d_low >= d_high else high_arm
    return arm if len(arm) >= 2 else None


# ------------------------------------------------------------------------------------------------ the stretch
def stretch_for(cfg: dict, data, ramp_kind: str, page: bool) -> str:
    """linear or log for a continuous raster: raster.stretch as given; auto is log on a page for a sequential count that is strongly skewed
    (no value below zero, the 98th percentile SKEW_RATIO times the median or more), else linear (a print map keeps its even stretch)."""
    asked = str(cfg.get("stretch") or "auto").lower()
    if asked in ("linear", "log"):
        if asked == "log" and np.asarray(data).size and float(np.nanmin(data)) < 0:
            return "linear"
        return asked
    if not page or ramp_kind != "sequential" or cfg.get("vmin") is not None or cfg.get("vmax") is not None:
        return "linear"
    d = np.asarray(data, float)
    d = d[np.isfinite(d)]
    if d.size < 20 or float(d.min()) < 0:
        return "linear"
    med, p98 = float(np.median(d)), float(np.percentile(d, 98))
    return "log" if p98 > 0 and p98 >= SKEW_RATIO * max(med, 1e-9) else "linear"


def log_values(a):
    """log10(1 + v) for v at or above 0 (a masked array stays masked)."""
    if np.ma.isMaskedArray(a):
        return np.ma.log10(1.0 + np.ma.maximum(a, 0.0))
    return np.log10(1.0 + np.maximum(np.asarray(a, float), 0.0))


def unlog(v: float) -> float:
    return float(10 ** float(v) - 1.0)


def log_fmt(fmt):
    """A value formatter for the stretched values: the label says the value itself, not its logarithm."""
    def f(v):
        return fmt(round(unlog(v), 6))
    return f
