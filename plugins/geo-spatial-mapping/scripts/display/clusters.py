"""display.clusters: which point layers a page gathers into numbered circles, decided once for both page engines.

    gathered(plan, defs, collections, ...)      {layer id: why} for the layers whose points are gathered at the opening view

A numbered circle says how many points lie there and hides what each one is: its class, its size, its place. So points are drawn as points
while they fit the opening view (their dots would cover less than `point_ink_share_max` of it) and while the page can carry them; points of
several kinds open as smaller dots where that is enough (`small_dots`); a layer whose
symbols are the picture (sized circles, charts, arrows, the dots of a dot-density layer) is not gathered at all. `webmap.controls: {cluster:
true}` gathers every other layer of `cluster_points_min` points or more, and false none.
"""
from __future__ import annotations

import math

import limits


def symbol_is_the_picture(l, d: dict, feats: list) -> bool:
    dots = any(isinstance(o, dict) and o.get("op") == "dot_density" for o in (l.spec if l is not None else {}).get("ops") or [])
    return bool((d.get("style") or {}).get("svgIcons")) or dots or any("dot_value" in (f.get("properties") or {}) for f in feats[:20])


def at_once(feats: list, d: dict, cumulative: bool) -> int:
    """How many points the opening view can hold together: a layer on the time slider shows one period of them, or all up to the last."""
    if not d.get("time") or cumulative:
        return len(feats)
    per: dict = {}
    for f in feats:
        t = f["properties"].get("_t", -1)
        per[t] = per.get(t, 0) + 1
    return max(per.values(), default=0)


def ink_share(n: int, d: dict) -> float:
    """The share of the opening view that `n` of a layer's dots cover, side by side."""
    r = float((d.get("style") or {}).get("radius") or 0) + float((d.get("style") or {}).get("pointWeight") or 0) / 2
    return n * math.pi * r * r / (limits.get("page_view_w_px") * limits.get("page_view_h_px"))


def many_kinds(l) -> bool:
    """A layer of points of several kinds: a numbered circle, or one kind drawn over the rest, hides what the layer is about."""
    return getattr(l, "cls", None) is not None and l.cls.kind == "categorical"


def small_dots(n: int, d: dict) -> dict | None:
    """The size of a layer's dots where `n` of them would cover more than `point_ink_share_max` of the opening view: {k: the part of their full
    size they open at, share: what they cover then}. They grow with the zoom until they have it (the engines read `style.dense`)."""
    share, most = ink_share(n, d), limits.get("point_ink_share_max")
    r = float((d.get("style") or {}).get("radius") or 0)
    if d.get("kind") != "point" or share <= most or r <= 0:
        return None
    k = min(1.0, max(math.sqrt(most / share), limits.get("page_radius_dense_min_px") / r))
    return {"k": round(k, 3), "share": share * k * k} if k < 1 else None


def gathered(plan, defs: list[dict], collections: dict, *, on: bool, asked: bool, too_many, cumulative: bool = False) -> dict[str, str]:
    """`on` is the page's cluster control and `asked` whether the MapSpec turned it on; `too_many(collection)` says whether a layer is more than
    a page holds as it is, so that its points come in tiles and the wide zooms can only show how many there are."""
    if not on:
        return {}
    by_id, out, peers, still = {str(x.id): x for x in plan.layers}, {}, [], False
    least = limits.get("cluster_points_min")
    for d in defs:
        lid, l = str(d["id"]), by_id.get(str(d["id"]))
        feats = (collections.get(d["id"]) or {}).get("features") or []
        if d.get("kind") != "point" or d.get("context") or symbol_is_the_picture(l, d, feats) or (not asked and l is not None and l.role == "proportional"):
            continue
        n = at_once(feats, d, cumulative)
        if not asked and many_kinds(l) and (small := small_dots(n, d)) and small["share"] <= limits.get("page_dense_ink_share_max"):
            continue
        alone = not d.get("time") and not d.get("side")
        if n > least and asked:
            out[lid] = "asked for (webmap.controls cluster)"
        elif n > least and too_many(collections[d["id"]]):
            out[lid] = f"{n:,} points are more than the page holds in one piece"
        elif n > least and ink_share(n, d) > limits.get("point_ink_share_max"):
            out[lid] = f"the dots of {n:,} points would cover {ink_share(n, d):.0%} of the opening view"
        elif alone and n >= limits.get("cluster_peer_points_min"):
            peers.append(lid)
        still = still or (alone and lid in out)
    return {**out, **({lid: "gathered like the other point layer, so the two counts compare" for lid in peers} if still else {})}
