"""Brand pack access. The plugin ships its default brand under brands/<slug>/; a brand a person adds (set_brand.py add / new) is a pack
folder outside the plugin (gmap_common.user_brand_roots). Nothing here reads another plugin."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

import gmap_common as gc


class BrandError(Exception):
    """A user-facing, one-line brand problem (never a traceback)."""


def sha256_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


_PACKS: dict = {}


def load_pack(slug: str) -> dict:
    """The brand pack's three files. 1.11.0: read once per process while the files are unchanged (a build asked for the pack a dozen times,
    a quarter of a second of YAML each map); every caller gets its own copy."""
    import copy
    d = gc.brand_dir(slug)
    if not (d / "PACK.json").is_file():
        raise BrandError(f"There is no brand '{slug}' here. {available_note()}")
    files = [d / "brand.json", d / "PACK.json", d / "map-tokens.yaml"]
    try:
        key = (str(d),) + tuple((f.stat().st_mtime_ns, f.stat().st_size) for f in files)
    except OSError:
        key = None
    if key is None or key not in _PACKS:
        got = {"slug": slug, "dir": d, "brand": json.loads(files[0].read_text(encoding="utf-8")), "pack": json.loads(files[1].read_text(encoding="utf-8")), "tokens": gc.load_yaml(files[2])}
        if key is None:
            return got
        for k in [k for k in _PACKS if k[0] == str(d)]:
            del _PACKS[k]
        _PACKS[key] = got
    return copy.deepcopy(_PACKS[key])


def available(manifest: dict | None = None) -> list[str]:
    """Shipped brands first, then the ones this person added (1.7.0)."""
    return gc.available_brands(manifest)


def origin(slug: str) -> str:
    """'shipped' for a brand the plugin carries, 'added' for a pack a person added, '' when there is no such brand."""
    d = gc.brand_dir(slug)
    if not (d / "PACK.json").is_file():
        return ""
    return "shipped" if d.parent == gc.plugin_root() / gc.BRANDS_DIRNAME else "added"


def brand_command() -> str:
    try:
        return f"/{gc.build_manifest()['plugin_name']}:brand"
    except Exception:  # noqa: BLE001 - a message helper never fails
        return "/geo-spatial-mapping:brand"


def available_note(manifest: dict | None = None) -> str:
    try:
        names = ", ".join(available(manifest))
    except Exception:  # noqa: BLE001
        names = ""
    try:
        searched = gc.brand_search_folders()
    except Exception:  # noqa: BLE001
        searched = []
    where = (" Folders searched: " + "; ".join(searched[:6]) + ".") if searched else ""      # 4.0.0 (GSC B-2): say where it looked
    return (f"Brands here: {names}. " if names else "") + f"Add your own with {brand_command()} (add a pack, or make one from a name, a colour and a logo)." + where


def brand_name(slug: str) -> str:
    return load_pack(slug)["brand"]["identity"]["name"]


DEFAULTS_FILE = "user-defaults.yaml"
SYNC_MARK = "user-settings.yaml"


def default_file() -> Path | None:
    """3.7.0 (Part D): the default-brand file that applies: this project's .geo-mapping/user-defaults.yaml first (a client project can carry
    its own), then the person's own folder (~/.geo-mapping/user-defaults.yaml), where `set` writes. None when there is neither."""
    for f in gc.settings_places(DEFAULTS_FILE):
        try:
            if f.is_file() and (gc.load_yaml(f) or {}).get("default_brand"):
                return f
        except Exception:  # noqa: BLE001 - an unreadable file is not a default
            continue
    return None


def shipped_brand_edits(manifest: dict | None = None) -> list[dict]:
    """3.7.0 (Part D item 5): shipped brand files that differ from the build (brand.json or map-tokens.yaml edited inside the installed plugin).
    An update restores them, so such an edit is lost: `set_brand.py adopt` keeps it as the person's own pack."""
    import hashlib
    try:
        m = manifest or gc.build_manifest()
    except FileNotFoundError:
        return []
    out = []
    for a in m.get("brand_assets") or []:
        d = gc.plugin_root() / gc.BRANDS_DIRNAME / a["brand"]
        for name, key in (("brand.json", "brand_json_sha256"), ("map-tokens.yaml", "tokens_sha256")):
            f = d / name
            if not f.is_file() or not a.get(key):
                continue
            if hashlib.sha256(f.read_bytes()).hexdigest() != a[key]:
                out.append({"brand": a["brand"], "file": str(f)})
    return out


def edit_findings(manifest: dict | None = None) -> list[dict]:
    eds = shipped_brand_edits(manifest)
    if not eds:
        return []
    slug = eds[0]["brand"]
    return [{"id": "MAP-BRAND-018", "severity": "WARN", "detail": [e["file"] for e in eds],
             "message": f"the shipped brand '{slug}' was edited inside the plugin ({', '.join(Path(e['file']).name for e in eds)}): the next update restores it and "
                        f"the edit is lost. Keep it as your own pack: set_brand.py adopt --slug NAME (or {brand_command()} adopt), then use NAME"}]


def user_default(manifest: dict) -> tuple[str | None, str | None]:
    """The per-user default brand.

    Order: the file written by geo-set-brand, then the plugin user-config option exposed as
    CLAUDE_PLUGIN_OPTION_DEFAULT_BRAND. Whether the host exposes user config is decided by spike P5.
    """
    if manifest.get("brand_selection", "selectable") != "selectable":
        return None, None
    f = default_file()
    if f is not None:
        try:
            v = (gc.load_yaml(f) or {}).get("default_brand")
        except Exception:  # noqa: BLE001
            v = None
        if v:
            return str(v), "file"
    v = os.environ.get("CLAUDE_PLUGIN_OPTION_DEFAULT_BRAND")
    if v:
        return v, "user-config"
    return None, None


def resolve(manifest: dict, spec_brand: str | None = None, request_brand: str | None = None) -> dict:
    """Resolve which brand applies (spec 11.4a): the one named, else this person's default, else the plugin's. Never asks; never
    substitutes silently. 1.7.0: a named brand may be one the person added."""
    here = available(manifest)

    def need(slug: str) -> str:
        if slug in here:
            return slug
        raise BrandError(f"There is no brand '{slug}' here. {available_note(manifest)}")

    named = request_brand or spec_brand
    if named:
        return {"brand": need(named), "rule": "named", "source": "request" if request_brand else "mapspec"}
    default, src = user_default(manifest)
    where = str(default_file()) if src == "file" and default_file() else ("the plugin option default_brand" if src == "user-config" else None)
    if default:
        if default in here:
            return {"brand": default, "rule": "user_default", "source": src, "from": where}
        # a stored default that is not here (its pack was removed, or lives in another project) is ignored, never an error; 3.7.0: said as a warning
        return {"brand": manifest["default_content_brand"], "rule": "edition_default", "source": "manifest", "from": where,
                "note": f"stored default '{default}' is not available here",
                "findings": [{"id": "MAP-BRAND-017", "severity": "WARN", "detail": where,
                              "message": f"your default brand '{default}' (set in {where}) is not found here, so this map uses {manifest['default_content_brand']}. "
                                         f"Bring the pack into this project (brand_copy to_project, or user_settings) or add it again"}]}
    out = {"brand": manifest["default_content_brand"], "rule": "edition_default", "source": "manifest", "from": None}
    brought = [d for d in [gc.workdir(), *gc.ancestor_workdirs(gc.workdir().parent)] if (d / SYNC_MARK).is_file()]   # 5.21.1: or the project's, above the job
    if gc.ephemeral_home() and not brought:
        out["findings"] = [{"id": "MAP-BRAND-017", "severity": "WARN", "detail": None,
                            "message": "no default brand is set in this project, and your own settings on your computer (brand, default, sources) were "
                                       f"not brought into it: this map uses {manifest['default_content_brand']}. Run the user_settings tool with this "
                                       "folder once to bring them in"}]
    return out


def house_accreditation(manifest: dict | None = None) -> dict:
    """The plugin's own hidden credit (file metadata only, never drawn): read from the shipped house pack."""
    m = manifest or gc.build_manifest()
    return json.loads((gc.plugin_root() / gc.BRANDS_DIRNAME / m["house_brand"] / "PACK.json").read_text(encoding="utf-8"))["accreditation"]


def logo_colors(brand: dict) -> set[str]:
    import re
    found: set[str] = set()
    logo = brand.get("logo", {})

    def walk(v):
        if isinstance(v, str) and "<svg" in v:
            found.update(re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)

    walk(logo)
    return found


def inter_font_path() -> Path:
    return gc.plugin_root() / "assets" / "fonts" / "inter" / "inter-latin-wght-normal.woff2"


def inter_font_face_css() -> str:
    data = base64.b64encode(inter_font_path().read_bytes()).decode("ascii")
    return ("@font-face{font-family:'Inter';font-style:normal;font-weight:100 900;font-display:swap;"
            f"src:url(data:font/woff2;base64,{data}) format('woff2');}}")


def accreditation_props(manifest: dict, slug: str) -> dict:
    """Hidden accreditation carried in metadata only; never rendered (spec 11.7)."""
    pack = load_pack(slug)
    acc = pack["pack"].get("accreditation") or house_accreditation(manifest)
    brand_hash = pack["pack"]["files"]["brand.json"][:12]
    return {
        "house": acc.get("html_label", "AcropolisDocs"),
        "house_url": acc.get("href", "https://acropolisdocs.com"),
        "plugin": manifest["plugin_name"],
        "plugin_version": manifest.get("version"),
        "brand_pack": f"{slug}@{brand_hash}",
        "content_brand": brand_name(slug),
    }
