"""Rendering engine for Foxden.

Wraps the spektrafilm runtime with three render paths:

* ``bake_lut``      - samples the per-pixel part of the spektrafilm pipeline
                       into a 3D LUT (~0.1 s). The browser applies it on the GPU
                       for live editing, and the server uses it for thumbnails
                       and "fast" exports.
* ``render_full``   - runs the complete physical simulation (grain, halation,
                       DIR-coupler diffusion, glare, scanner sharpening).
* ``render_fast``   - LUT + lightweight grain/halation approximations in numpy.

All images enter the engine as linear ProPhoto RGB float32 arrays.
"""
from __future__ import annotations

import copy
import dataclasses
import os
import hashlib
import json
import math
import re
import threading
from functools import lru_cache

import numpy as np
from numba import njit, prange

import denoise

# --------------------------------------------------------------------------
# constants shared with the browser renderer (static/app.js) - keep in sync
LUT_N = 41
EV_LO = -12.0          # LUT input range, stops relative to 18% grey
EV_SPAN = 18.0
MID = 0.18
PREVIEW_LONG = 2048     # cached working preview, long edge
THUMB_LONG = 420
HALO_SIGMA_FRAC = 0.0035  # blur used by the halation approximation (fraction of long edge)
HALO_DOWNSCALE = 4

PROPHOTO_Y = np.array([0.2880402, 0.7118741, 0.0000857])
XYZ_TO_PROPHOTO = np.array([
    [1.3459433, -0.2556075, -0.0511118],
    [-0.5445989, 1.5081673, 0.0205351],
    [0.0, 0.0, 1.2118128],
])

FILM_FORMATS = {
    "half": ("Half frame", 24.0),
    "35": ("35mm", 36.0),
    "645": ("645", 56.0),
    "66": ("6x6", 56.0),
    "67": ("6x7", 70.0),
    "69": ("6x9", 84.0),
    "45": ("4x5", 120.0),
}

DEFAULTS = {
    "film": "kodak_portra_400",
    "print": "kodak_portra_endura",
    "scan_film": False,
    # scene (pre-film) - applied on the GPU, instant
    "auto_exposure": True,
    "exposure": 0.0,
    "temp": 0.0,
    "tint": 0.0,
    # negative / enlarger - baked into the LUT
    "neg_exposure": 0.0,
    "print_exposure": 0.0,
    "y_filter": 0.0,
    "m_filter": 0.0,
    "preflash": 0.0,
    "contrast": 1.0,
    "couplers": 1.0,
    # finishing
    "saturation": 0.0,
    # color wheels, applied last: [x, y, brightness], each -1..1 (x, y: position on the wheel)
    "wheel_shadows": [0.0, 0.0, 0.0],
    "wheel_midtones": [0.0, 0.0, 0.0],
    "wheel_highlights": [0.0, 0.0, 0.0],
    # spatial / stochastic (full simulation; approximated live)
    "grain": True,
    "grain_size": 1.0,
    "format": "35",
    "halation": 1.0,
    "scatter": 1.0,
    "sharpen": 0.7,
    # noise reduction, before the film simulation (see denoise.py)
    "nr_ai": False,
    "nr_ai_amount": 80.0,
    "nr_luma": 0.0,
    "nr_detail": 50.0,
    "nr_color": 0.0,
    # geometry
    "rotate": 0,
    "crop": [0.0, 0.0, 1.0, 1.0],
    # sparse overrides of any spektrafilm runtime parameter, keyed by dotted path
    # (diffusion filters, advanced halation/grain/couplers/glare/scanner/spectral options)
    "adv": {},
    # AI removals: brush strokes in source-image coordinates
    # [{"pts": [[u, v], ...] (0..1 of width/height), "r": radius as fraction of the long edge}]
    "heal": [],
}

LUT_KEYS = ["film", "print", "scan_film", "neg_exposure", "print_exposure",
            "y_filter", "m_filter", "preflash", "contrast", "couplers", "adv"]

GROUPS = {
    "stock": ["film", "print", "scan_film"],
    "exposure": ["auto_exposure", "exposure"],
    "wb": ["temp", "tint"],
    "enlarger": ["neg_exposure", "print_exposure", "y_filter", "m_filter", "preflash"],
    "tone": ["contrast", "couplers", "saturation"],
    "wheels": ["wheel_shadows", "wheel_midtones", "wheel_highlights"],
    "effects": ["grain", "grain_size", "format", "halation", "scatter", "sharpen"],
    "denoise": ["nr_ai", "nr_ai_amount", "nr_luma", "nr_detail", "nr_color"],
    "advanced": ["adv"],
    "remove": ["heal"],
    "geometry": ["rotate", "crop"],
}


def normalize_settings(s: dict | None) -> dict:
    out = copy.deepcopy(DEFAULTS)
    if s:
        for k, v in s.items():
            if k in out:
                out[k] = v
    out["crop"] = [float(x) for x in out["crop"]]
    out["rotate"] = int(out["rotate"]) % 4
    adv = out.get("adv") or {}
    allowed = adv_paths()
    out["adv"] = {k: v for k, v in adv.items() if k in allowed} if isinstance(adv, dict) else {}
    out["heal"] = _clean_heal(out.get("heal"))
    for k in GROUPS["wheels"]:
        out[k] = _clean_wheel(out[k])
    out.update(denoise.params(out))
    return out


def _clean_wheel(v) -> list[float]:
    """[x, y, brightness] with (x, y) inside the wheel; anything unreadable is neutral."""
    try:
        x, y, level = (float(c) for c in v)
    except (TypeError, ValueError):
        return [0.0, 0.0, 0.0]
    if not all(math.isfinite(c) for c in (x, y, level)):
        return [0.0, 0.0, 0.0]
    r = max(1.0, math.hypot(x, y))
    return [round(x / r, 4), round(y / r, 4), round(min(1.0, max(-1.0, level)), 4)]


# --------------------------------------------------------------------------
# advanced options: built from spektrafilm's own GUI manifest (labels, ranges, tooltips)

# paths driven by the main panel or by the app itself
_ADV_EXCLUDE = {
    "camera.exposure_compensation_ev", "camera.auto_exposure", "camera.film_format_mm",
    "camera.auto_exposure_method", "film_render.dir_couplers.amount", "film_render.halation.halation_amount",
    "film_render.halation.scatter_amount", "film_render.grain.active", "film_render.grain.particle_area_um2",
    "enlarger.preflash_exposure", "enlarger.print_exposure", "enlarger.y_filter_shift", "enlarger.m_filter_shift",
    "film_render.density_curve_gamma", "scanner.unsharp_mask",
}
# paths that digest_params() overwrites with per-stock values; user overrides are re-applied after it
_STOCK_SPECIFIC = {
    "film_render.halation.halation_first_sigma_um", "film_render.halation.halation_strength",
    "film_render.dir_couplers.gamma_samelayer_rgb", "film_render.dir_couplers.gamma_interlayer_r_to_gb",
    "film_render.dir_couplers.gamma_interlayer_g_to_rb", "film_render.dir_couplers.gamma_interlayer_b_to_rg",
}
_EXTRA_FIELDS = [  # (section id, path, label, tooltip, min, max, step, tier)
    ("optics", "camera.lens_blur_um", "Camera lens blur (µm)", "Gaussian sigma of the camera lens blur, in µm on the film.", 0, 30, 0.1, "basic"),
    ("optics", "enlarger.lens_blur", "Enlarger lens blur", "Gaussian sigma of the enlarger lens blur.", 0, 10, 0.05, "basic"),
    ("optics", "enlarger.print_exposure_compensation", "Print exposure compensation",
     "Auto-adjust the print exposure for the negative exposure (keeps mid-grey constant).", None, None, None, "basic"),
    ("optics", "enlarger.illuminant", "Enlarger illuminant", "Light source of the virtual enlarger.", None, None, None, "dev"),
    ("couplers", "film_render.dir_couplers.diffusion_tail_um", "diffusion tail (µm)", "Exponential tail of inhibitor diffusion.", 0, 600, 5, "dev"),
    ("couplers", "film_render.dir_couplers.diffusion_tail_weight", "diffusion tail weight", "", 0, 1, 0.01, "dev"),
]
_SECTION_OF_GROUP = {
    "camera.diffusion_filter": ("diff_cam", "Lens diffusion filter"),
    "enlarger.diffusion_filter": ("diff_enl", "Enlarger diffusion filter"),
    "film_render.halation": ("halation", "Halation & scatter"),
    "film_render.grain": ("grain", "Grain (advanced)"),
    "film_render.dir_couplers": ("couplers", "DIR couplers"),
    "print_render.glare": ("glare", "Print glare"),
    "print_render.density_curves_morph": ("chem", "Print chemistry"),
    "enlarger": ("preflash", "Pre-flash filters"),
    "scanner": ("scanner", "Scanner"),
    "io.input_gamut_compress": ("gamut", "Gamut compression"),
    "io.output_gamut_compress": ("gamut", "Gamut compression"),
}
_SECTION_ORDER = ["diff_cam", "diff_enl", "halation", "grain", "couplers", "glare", "chem", "preflash",
                  "optics", "scanner", "spectral", "gamut"]
_SECTION_TITLES = {"optics": "Lenses & enlarger", "spectral": "Spectral reconstruction"}


def _get_path(obj, path):
    for part in path.split("."):
        obj = getattr(obj, part)
    return obj


def _set_path(obj, path, value):
    parts = path.split(".")
    owners = [obj]
    for part in parts[:-1]:
        owners.append(getattr(owners[-1], part))
    obj = owners[-1]
    cur = getattr(obj, parts[-1])
    if isinstance(cur, bool):
        value = bool(value)
    elif isinstance(cur, int):
        value = int(round(float(value)))
    elif isinstance(cur, float):
        value = float(value)
    elif isinstance(cur, tuple):
        value = tuple(type(c)(v) if isinstance(c, (int, float)) and not isinstance(c, bool) else v
                      for c, v in zip(cur, value))
    value = _safe_value(path, value)
    # print chemistry and gamut compression are read-only objects: swap in a changed copy
    while type(obj).__dataclass_params__.frozen:
        obj = dataclasses.replace(obj, **{parts[len(owners) - 1]: value})
        value = obj
        owners.pop()
        obj = owners[-1]
    setattr(obj, parts[len(owners) - 1], value)


def _safe_value(path, value):
    """Keep typed-in numbers inside what the film engine can render (it stops with an error otherwise)."""
    if path.startswith("print_render.density_curves_morph.") and not isinstance(value, bool):
        return min(1.0, max(0.0, value)) if path.endswith("developer_exhaustion") else min(5.0, max(0.1, value))
    if path.endswith("gamut_compress.knee"):
        start = min(0.99, max(0.0, value[0]))
        return (start, max(start + 0.01, value[1]), max(0.1, value[2]))
    return value


def _jsonable(v):
    if isinstance(v, tuple):
        return [_jsonable(x) for x in v]
    if hasattr(v, "item"):
        return v.item()
    return v


@lru_cache(maxsize=1)
def adv_schema() -> list[dict]:
    """Sections of advanced controls, generated from spektrafilm_gui.param_manifest."""
    import io as _io
    import contextlib
    with contextlib.redirect_stdout(_io.StringIO()):
        p = build_params(normalize_settings_basic({}))
    fields: list[tuple[str, object, str | None]] = []  # (section, spec, group title)
    try:
        import spektrafilm_gui.param_manifest as pm
        for g in pm.ALL_MANIFESTS:
            sec = _SECTION_OF_GROUP.get(g.group_path)
            if not sec:
                continue
            for f in g.fields:
                fields.append((sec[0], f, None))
        for f in getattr(pm, "SPECTRAL_PANEL_FIELDS", ()):
            fields.append(("spectral", f, None))
    except Exception:  # manifest unavailable: diffusion filters only
        pm = None
    sections: dict[str, dict] = {}

    def add(sec_id, path, label, tip, mn, mx, step, tier, choices=None):
        if path in _ADV_EXCLUDE:
            return
        try:
            cur = _get_path(p, path)
        except AttributeError:
            return
        title = next((t for k, (sid, t) in _SECTION_OF_GROUP.items() if sid == sec_id), _SECTION_TITLES.get(sec_id, sec_id))
        sec = sections.setdefault(sec_id, {"id": sec_id, "title": title, "fields": []})
        if any(f["path"] == path for f in sec["fields"]):
            return
        if isinstance(cur, bool):
            kind = "bool"
        elif choices is not None or isinstance(cur, str):
            kind = "enum"
        elif isinstance(cur, tuple):
            kind = "vec"
        elif isinstance(cur, int):
            kind = "int"
        else:
            kind = "float"
        d = _jsonable(cur)
        if kind in ("float", "int", "vec"):
            ref = max([abs(x) for x in (d if isinstance(d, list) else [d])] + [0.0])
            step = step or (1 if kind == "int" else 0.01)
            mn = 0 if mn is None else mn
            mx = mx if mx is not None else max(ref * 4, step * 40, 1.0)
        leaf = path.rsplit(".", 1)[-1]
        if path.startswith("io.input_gamut"):
            label = "input " + (label or leaf.replace("_", " "))
        elif path.startswith("io.output_gamut"):
            label = "output " + (label or leaf.replace("_", " "))
        sec["fields"].append({"path": path, "label": label or leaf.replace("_", " "), "tip": tip or "",
                              "kind": kind, "n": len(d) if isinstance(d, list) else 1,
                              "min": mn, "max": mx, "step": step, "tier": tier,
                              "choices": choices if choices is not None else ([d] if kind == "enum" else None)})

    for sec_id, f, _ in fields:
        choices = [e.value for e in f.enum] if getattr(f, "enum", None) else None
        add(sec_id, f.path, f.label, f.tooltip, f.min, f.max, f.step, f.tier, choices)
    for sec_id, path, label, tip, mn, mx, step, tier in _EXTRA_FIELDS:
        choices = None
        if path == "enlarger.illuminant":
            try:
                from spektrafilm.model.illuminants import Illuminants
                choices = [e.value for e in Illuminants]
            except Exception:
                choices = None
        add(sec_id, path, label, tip, mn, mx, step, tier, choices)
    # diffusion filters are the headline feature: always "basic" for family/strength/active
    for sid in ("diff_cam", "diff_enl"):
        for f in sections.get(sid, {}).get("fields", []):
            if f["path"].endswith((".active", ".filter_family", ".strength", ".halo_warmth", ".spatial_scale")):
                f["tier"] = "basic"
    return [sections[k] for k in _SECTION_ORDER if k in sections]


@lru_cache(maxsize=1)
def adv_paths() -> frozenset:
    return frozenset(f["path"] for sec in adv_schema() for f in sec["fields"])


def normalize_settings_basic(s: dict) -> dict:
    out = copy.deepcopy(DEFAULTS)
    out.update(s)
    out["adv"] = {}
    return out


@lru_cache(maxsize=64)
def adv_defaults(film: str, print_: str) -> dict:
    """Effective (digested, stock-specific) value of every advanced path for a film/print pair."""
    import io as _io
    import contextlib
    from spektrafilm import digest_params
    s = normalize_settings_basic({"film": film, "print": print_})
    with contextlib.redirect_stdout(_io.StringIO()):
        d = digest_params(build_params(s))
    return {path: _jsonable(_get_path(d, path)) for path in adv_paths()}


def make_params(s: dict, *, lut: bool = False, crop_long_frac: float = 1.0, film_format_mm: float | None = None,
                drop: tuple[str, ...] = ()):
    """Build + digest params, applying advanced overrides (re-applied after per-stock digest defaults)."""
    from spektrafilm import digest_params
    p = build_params(s, lut=lut, crop_long_frac=crop_long_frac)
    adv = {k: v for k, v in (s.get("adv") or {}).items() if k not in drop}
    for path, v in adv.items():
        try:
            _set_path(p, path, v)
        except Exception:
            pass
    for path in drop:
        if path.endswith(".active"):
            _set_path(p, path, False)
    if film_format_mm is not None:
        p.camera.film_format_mm = film_format_mm
    if not lut:
        p.settings.use_enlarger_lut = True
        p.settings.use_scanner_lut = True
    d = digest_params(p)
    for path in _STOCK_SPECIFIC & adv.keys():
        if lut and path.startswith("film_render.halation"):
            continue
        _set_path(d, path, adv[path])
    return d


# live-preview approximation of the diffusion filters (the full simulation is exact)
_FAMILY_APPROX = {  # bloom radius relative to Black Pro-Mist, scatter amount
    "glimmerglass": (0.68, 0.55), "black_pro_mist": (1.0, 0.8), "pro_mist": (1.7, 1.0), "cinebloom": (2.6, 1.2),
}


def diffusion_approx(s: dict, which: str) -> tuple[float, float]:
    """(amount, bloom sigma as fraction of the frame long edge) for 'camera' or 'enlarger'."""
    adv = s.get("adv") or {}
    pre = f"{which}.diffusion_filter."
    if not adv.get(pre + "active", False):
        return 0.0, 0.0
    fam = adv.get(pre + "filter_family", "black_pro_mist")
    strength = float(adv.get(pre + "strength", 0.5))
    scale = float(adv.get(pre + "spatial_scale", 1.0))
    r, a = _FAMILY_APPROX.get(fam, (1.0, 0.8))
    fmt_mm = FILM_FORMATS.get(str(s["format"]), FILM_FORMATS["35"])[1]
    amount = 0.16 * a * max(strength, 0.0) ** 0.8
    sigma_frac = 0.0106 * r * scale * (36.0 / fmt_mm)
    return min(amount, 0.6), sigma_frac


# --------------------------------------------------------------------------
# stocks

@lru_cache(maxsize=1)
def list_stocks():
    import bwstocks
    bwstocks.register()
    from spektrafilm.profiles.io import list_profiles, load_profile
    films, prints = [], []
    for sid in list_profiles():
        try:
            info = load_profile(sid).info
        except Exception:  # pragma: no cover - broken profile
            continue
        entry = {"id": sid, "name": info.name, "type": info.type,
                 "use": info.use, "target_print": info.target_print,
                 "mono": info.channel_model == "bw", "iso": film_iso(sid)}
        if info.stage == "printing":
            prints.append(entry)
        elif info.stage == "filming":
            films.append(entry)
    films.sort(key=lambda e: e["name"])
    prints.sort(key=lambda e: e["name"])
    return {"films": films, "prints": prints}


def film_iso(film_id: str) -> float:
    import bwstocks
    if film_id in bwstocks.ISO:
        return float(bwstocks.ISO[film_id])
    m = re.search(r"(\d{2,4})", film_id)
    return float(m.group(1)) if m else 200.0


@lru_cache(maxsize=16)
def _base_params(film: str, print_: str):
    import bwstocks
    bwstocks.register()
    from spektrafilm import init_params
    return init_params(film_profile=film, print_profile=print_)


def build_params(s: dict, *, lut: bool = False, crop_long_frac: float = 1.0):
    """Map gallery settings onto spektrafilm RuntimePhotoParams (undigested)."""
    from spektrafilm.runtime.params_builder import clone_runtime_params
    p = clone_runtime_params(_base_params(s["film"], s["print"]))
    p.io.input_color_space = "ProPhoto RGB"
    p.io.input_cctf_decoding = False
    p.io.output_color_space = "sRGB"
    p.io.output_cctf_encoding = True
    p.io.scan_film = bool(s["scan_film"])

    p.camera.auto_exposure = False          # exposure is applied by us, identically on GPU
    p.camera.exposure_compensation_ev = float(s["neg_exposure"])
    p.enlarger.print_exposure = float(2.0 ** float(s["print_exposure"]))
    p.enlarger.y_filter_shift = float(s["y_filter"])
    p.enlarger.m_filter_shift = float(s["m_filter"])
    p.enlarger.preflash_exposure = float(s["preflash"])
    p.film_render.density_curve_gamma = float(s["contrast"])
    p.film_render.dir_couplers.amount = float(s["couplers"])
    if p.film.info.channel_model == "bw":
        # B&W: no colour-adaptation data, and DIR couplers are a colour-film mechanism
        p.settings.apply_hanatos2025_adaptation_window = False
        p.settings.apply_hanatos2025_adaptation_surface = False
        p.film_render.dir_couplers.amount = 0.0

    fmt_mm = FILM_FORMATS.get(str(s["format"]), FILM_FORMATS["35"])[1]
    p.camera.film_format_mm = fmt_mm * max(0.05, crop_long_frac)

    g = p.film_render.grain
    g.active = bool(s["grain"])
    g.particle_area_um2 = float(np.clip(film_iso(s["film"]) / 1000.0, 0.05, 1.2) * float(s["grain_size"]))
    p.film_render.halation.halation_amount = float(s["halation"])
    p.film_render.halation.scatter_amount = float(s["scatter"])
    p.scanner.unsharp_mask = (0.7, float(s["sharpen"]))

    if lut:
        p.debug.deactivate_spatial_effects = True
        p.debug.deactivate_stochastic_effects = True
        p.film_render.halation.boost_ev = 0.0
        p.scanner.white_correction = False
        p.scanner.black_correction = False
        p.scanner.unsharp_mask = (0.0, 0.0)
    return p


# --------------------------------------------------------------------------
# LUT

_lut_lock = threading.Lock()
_lut_cache: dict[str, np.ndarray] = {}


def lut_key(s: dict) -> str:
    look = {k: (round(float(s[k]), 4) if isinstance(s[k], (int, float)) and not isinstance(s[k], bool) else s[k])
            for k in LUT_KEYS}
    return hashlib.sha1(json.dumps(look, sort_keys=True).encode()).hexdigest()[:16]


def _lut_grid() -> np.ndarray:
    g = np.linspace(0.0, 1.0, LUT_N)
    lin = MID * 2.0 ** (EV_LO + g * EV_SPAN)
    r, gg, b = np.meshgrid(lin, lin, lin, indexing="ij")
    return np.stack([r, gg, b], -1).reshape(LUT_N * LUT_N, LUT_N, 3).astype(np.float64)


def bake_lut(s: dict) -> tuple[str, np.ndarray]:
    """Return (key, lut) where lut[r, g, b] -> display sRGB (float32, N^3x3)."""
    from spektrafilm import Simulator, digest_params
    key = lut_key(s)
    with _lut_lock:
        hit = _lut_cache.get(key)
        if hit is not None:
            return key, hit
        params = make_params(s, lut=True)
        out = Simulator(params).process(_lut_grid())
        lut = np.clip(np.asarray(out, dtype=np.float32), 0.0, 1.0).reshape(LUT_N, LUT_N, LUT_N, 3)
        if is_mono(s):
            lut = to_mono(lut)
        lut = np.ascontiguousarray(lut)
        if len(_lut_cache) > 256:
            _lut_cache.pop(next(iter(_lut_cache)))
        _lut_cache[key] = lut
        return key, lut


@njit(parallel=True, fastmath=True, cache=True)
def _apply_lut_nb(img, lut, gains, lo, span):
    h, w, _ = img.shape
    n = lut.shape[0]
    out = np.empty((h, w, 3), np.float32)
    inv_ln2 = 1.0 / math.log(2.0)
    for y in prange(h):
        for x in range(w):
            idx = np.empty(3, np.int64)
            fr = np.empty(3, np.float32)
            for c in range(3):
                v = img[y, x, c] * gains[c]
                if v < 1e-12:
                    v = 1e-12
                u = (math.log(v / 0.18) * inv_ln2 - lo) / span
                if u < 0.0:
                    u = 0.0
                elif u > 1.0:
                    u = 1.0
                f = u * (n - 1)
                i = int(f)
                if i > n - 2:
                    i = n - 2
                idx[c] = i
                fr[c] = f - i
            r0, g0, b0 = idx[0], idx[1], idx[2]
            fr_, fg, fb = fr[0], fr[1], fr[2]
            for c in range(3):
                c000 = lut[r0, g0, b0, c]
                c100 = lut[r0 + 1, g0, b0, c]
                c010 = lut[r0, g0 + 1, b0, c]
                c110 = lut[r0 + 1, g0 + 1, b0, c]
                c001 = lut[r0, g0, b0 + 1, c]
                c101 = lut[r0 + 1, g0, b0 + 1, c]
                c011 = lut[r0, g0 + 1, b0 + 1, c]
                c111 = lut[r0 + 1, g0 + 1, b0 + 1, c]
                c00 = c000 + (c100 - c000) * fr_
                c10 = c010 + (c110 - c010) * fr_
                c01 = c001 + (c101 - c001) * fr_
                c11 = c011 + (c111 - c011) * fr_
                c0 = c00 + (c10 - c00) * fg
                c1 = c01 + (c11 - c01) * fg
                out[y, x, c] = c0 + (c1 - c0) * fb
    return out


def apply_lut(img: np.ndarray, lut: np.ndarray, gains: np.ndarray) -> np.ndarray:
    return _apply_lut_nb(np.ascontiguousarray(img, dtype=np.float32), lut,
                         np.asarray(gains, dtype=np.float32), np.float32(EV_LO), np.float32(EV_SPAN))


# --------------------------------------------------------------------------
# scene adjustments (mirror of the GPU shader)

def _daylight_xy(t: float) -> tuple[float, float]:
    t = min(max(t, 4000.0), 25000.0)
    if t <= 7000.0:
        x = -4.6070e9 / t**3 + 2.9678e6 / t**2 + 0.09911e3 / t + 0.244063
    else:
        x = -2.0064e9 / t**3 + 1.9018e6 / t**2 + 0.24748e3 / t + 0.237040
    y = -3.0 * x * x + 2.870 * x - 0.275
    return x, y


def _white_rgb(t: float) -> np.ndarray:
    x, y = _daylight_xy(t)
    xyz = np.array([x / y, 1.0, (1.0 - x - y) / y])
    return XYZ_TO_PROPHOTO @ xyz


def scene_gains(s: dict, auto_ev: float) -> np.ndarray:
    """Per-channel linear gains: exposure + auto exposure + temperature/tint."""
    temp, tint = float(s["temp"]), float(s["tint"])
    t_ref = 6500.0
    t_light = 1e6 / (1e6 / t_ref - temp * 1.0)  # +temp => assume cooler light => warmer image
    g = _white_rgb(t_ref) / _white_rgb(t_light)
    g[1] *= 2.0 ** (-tint * 0.006)
    g /= float(PROPHOTO_Y @ g)
    ev = float(s["exposure"]) + (float(auto_ev) if s["auto_exposure"] else 0.0)
    return (g * 2.0 ** ev).astype(np.float32)


def estimate_illuminant(rgb: np.ndarray) -> np.ndarray:
    """Colour of the light in a linear (as-shot) ProPhoto image, normalized to mean 1.

    Shades-of-grey start, then re-weighted towards bright, near-neutral surfaces (whites,
    greys, skin highlights), so large coloured areas (foliage, walls) don't pull it off.
    Clipped and very dark pixels are ignored.
    """
    px = np.asarray(rgb, np.float64).reshape(-1, 3)
    px = px[np.all(np.isfinite(px), 1)]
    lum = px @ PROPHOTO_Y
    mx = px.max(1)
    lo, hi = np.percentile(lum, [3, 97])
    clip = np.percentile(mx, 99.5) * 0.97
    ok = (lum > max(lo, 1e-6)) & (lum < hi) & (mx < clip) & (px.min(1) > 0)
    if ok.sum() < 200:
        ok = (lum > 1e-6) & (px.min(1) > 0)
    if ok.sum() < 10:
        return np.ones(3)
    p, l = px[ok], lum[ok]
    e = np.power(np.mean(p ** 4, 0), 0.25)
    for _ in range(5):
        c = np.log(p / e)
        c -= c.mean(1, keepdims=True)
        w = np.exp(-((np.sqrt((c ** 2).sum(1)) / 0.12) ** 2)) * l
        if w.sum() < 1e-12 or (w > 0.05 * w.max()).sum() < 50:
            break
        e = (p * w[:, None]).sum(0) / w.sum()
    return e / e.mean()


def auto_white_balance(rgb: np.ndarray) -> tuple[float, float]:
    """(temp, tint) slider values that make the estimated light neutral."""
    e = estimate_illuminant(rgb)

    def gains(temp, tint):
        return scene_gains({"temp": temp, "tint": tint, "exposure": 0.0, "auto_exposure": False}, 0.0).astype(np.float64)

    def err(temp, tint):
        v = np.log(gains(temp, tint) * e)
        return float(((v - v.mean()) ** 2).sum())

    # temperature balances red against blue; tint then levels green against them
    temps = np.arange(-100.0, 100.01, 0.5)
    rb = [abs(np.log(gains(t, 0.0) * e)[[0, 2]] @ [1, -1]) for t in temps]
    t0 = float(temps[int(np.argmin(rb))])
    g = gains(t0, 0.0) * e
    n0 = float(np.clip(np.log2(g[1] / np.sqrt(g[0] * g[2])) / 0.006, -100, 100))
    best = min(((err(t, n), t, n) for t in np.arange(t0 - 3, t0 + 3.01, 0.25)
                for n in np.arange(n0 - 6, n0 + 6.01, 0.5)))
    return float(np.clip(round(best[1]), -100, 100)), float(np.clip(round(best[2]), -100, 100))


def is_mono(s: dict) -> bool:
    """B&W film, or printing on a B&W print stock: the output is a neutral monochrome image."""
    import bwstocks
    return bwstocks.is_bw(s.get("film", "")) or (not s.get("scan_film") and bwstocks.is_bw(s.get("print", "")))


def to_mono(rgb: np.ndarray) -> np.ndarray:
    """Display-referred luminance copied to R, G, B (same weights as the GPU preview)."""
    y = rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722
    return np.repeat(y[..., None], 3, axis=-1).astype(np.float32, copy=False)


def finish(out: np.ndarray, s: dict) -> np.ndarray:
    """Last step of every render path: monochrome for B&W stocks, otherwise saturation; then the color wheels.

    The wheels come after the B&W conversion, so they can tone a B&W photo."""
    out = to_mono(out) if is_mono(s) else apply_saturation(out, float(s["saturation"]))
    return apply_wheels(out, s)


def wheel_params(s: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Per-channel (lift, gamma exponent, gain) for the color wheels, or None when all are centred.

    Mirrored in static/app.js (wheelParams). The wheel is laid out like a vectorscope (x = Cb, y = Cr,
    Rec. 709), so pushing towards a colour adds that colour without changing brightness much."""
    wheels = [s["wheel_shadows"], s["wheel_midtones"], s["wheel_highlights"]]
    if not any(c for w in wheels for c in w):
        return None
    (ls, ms, hs) = (np.array([1.5748 * y, -0.1873 * x - 0.4681 * y, 1.8556 * x]) for x, y, _ in wheels)
    lift = 0.12 * ls + 0.2 * wheels[0][2]
    power = 2.0 ** -(0.5 * ms + wheels[1][2])
    gain = 2.0 ** (0.3 * hs + 0.7 * wheels[2][2])
    return lift.astype(np.float32), power.astype(np.float32), gain.astype(np.float32)


@njit(parallel=True, fastmath=True, cache=True)
def _apply_wheels_nb(img, lift, power, gain):
    h, w, _ = img.shape
    out = np.empty((h, w, 3), np.float32)
    for y in prange(h):
        for x in range(w):
            for c in range(3):
                v = min(max(img[y, x, c], np.float32(0.0)), np.float32(1.0))
                v = gain[c] * (v + lift[c] * (np.float32(1.0) - v))
                v = v ** power[c] if v > 0.0 else np.float32(0.0)
                out[y, x, c] = min(v, np.float32(1.0))
    return out


def apply_wheels(rgb: np.ndarray, s: dict) -> np.ndarray:
    """Shadows = lift (white stays put), midtones = gamma (both ends stay), highlights = gain (black stays)."""
    p = wheel_params(s)
    if p is None:
        return rgb
    return _apply_wheels_nb(np.ascontiguousarray(rgb, dtype=np.float32), *p)


def apply_saturation(rgb: np.ndarray, sat: float) -> np.ndarray:
    if abs(sat) < 1e-6:
        return rgb
    k = 1.0 + sat / 100.0
    luma = rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    return np.clip(luma[..., None] + (rgb - luma[..., None]) * k, 0.0, 1.0)


# --------------------------------------------------------------------------
# geometry

def apply_geometry(img: np.ndarray, s: dict) -> tuple[np.ndarray, float]:
    """Rotate (quarter turns clockwise) then crop. Returns (image, long-edge fraction kept)."""
    k = int(s["rotate"]) % 4
    if k:
        img = np.rot90(img, k=-k)
    x, y, w, h = s["crop"]
    H, W = img.shape[:2]
    x0, y0 = int(round(x * W)), int(round(y * H))
    x1, y1 = int(round((x + w) * W)), int(round((y + h) * H))
    x0, y0 = max(0, min(W - 1, x0)), max(0, min(H - 1, y0))
    x1, y1 = max(x0 + 1, min(W, x1)), max(y0 + 1, min(H, y1))
    out = img[y0:y1, x0:x1]
    frac = max(out.shape[:2]) / max(H, W)
    return np.ascontiguousarray(out), frac


def resize_long(img: np.ndarray, long_edge: int) -> np.ndarray:
    """Fast anti-aliased downscale (box pre-filter + bilinear)."""
    from skimage.transform import resize
    h, w = img.shape[:2]
    m = max(h, w)
    if m <= long_edge:
        return img
    f = m // long_edge
    if f >= 2:
        hh, ww = (h // f) * f, (w // f) * f
        img = img[:hh, :ww].reshape(hh // f, f, ww // f, f, -1).mean(axis=(1, 3), dtype=np.float32)
        h, w = img.shape[:2]
        m = max(h, w)
    if m > long_edge:
        sc = long_edge / m
        img = resize(img, (max(1, round(h * sc)), max(1, round(w * sc))), order=1,
                     preserve_range=True, anti_aliasing=False).astype(np.float32)
    return img.astype(np.float32, copy=False)


# --------------------------------------------------------------------------
# decoding

from engine_formats import ALL_EXT, HEIF_EXT, IMG_EXT, RAW_EXT  # noqa: E402,F401


def decode(path: str, *, fast: bool = False) -> np.ndarray:
    """Decode any supported file to linear ProPhoto RGB float32, with bounded memory.

    RAW files: LibRaw demosaic with camera white balance (fast=True uses half-size demosaic).
    Float TIFF/EXR: assumed linear ProPhoto RGB (the spektrafilm/darktable convention).
    8/16-bit JPEG/PNG/TIFF: assumed display sRGB and linearised. HEIC: embedded colour space.

    fast=True (import) shrinks the image while decoding, to about the preview size, so a 50 MP
    file never exists in memory as full-size floats. Colour conversion runs in float32 strips.
    """
    import os
    ext = os.path.splitext(path)[1].lower()
    target = PREVIEW_LONG if fast else None
    if ext in RAW_EXT:
        return _decode_raw(path, fast=fast, target=target)
    if ext in HEIF_EXT:
        return _decode_heif(path, target)
    if ext in (".jpg", ".jpeg"):
        from PIL import Image, ImageOps
        im = Image.open(path)
        if target:
            im.draft("RGB", (max(1, im.width * target // max(im.size)), max(1, im.height * target // max(im.size))))
        im = ImageOps.exif_transpose(im).convert("RGB")
        return _to_prophoto(np.asarray(im), 255.0, _pil_space(im), linear=False, target=target)

    import OpenImageIO as oiio
    inp = oiio.ImageInput.open(path)
    if not inp:
        raise IOError(f"cannot open {path}")
    try:
        spec = inp.spec()
        base = spec.format.basetype
        is_float = base in (oiio.FLOAT, oiio.HALF, oiio.DOUBLE)
        if is_float:
            fmt, maxv = oiio.FLOAT, 1.0
        elif base in (oiio.UINT8, oiio.INT8):
            fmt, maxv = oiio.UINT8, 255.0
        else:
            fmt, maxv = oiio.UINT16, 65535.0
        px = np.asarray(inp.read_image(fmt)).reshape(spec.height, spec.width, spec.nchannels)
        orientation = int(spec.get_int_attribute("Orientation", 1))
    finally:
        inp.close()
    if px.shape[2] < 3:     # grey, maybe with transparency
        px = np.repeat(px[..., :1], 3, axis=2)
    px = _orient(px[..., :3], orientation)
    if is_float and ext in {".tif", ".tiff", ".exr"}:
        return _to_prophoto(px, 1.0, "ProPhoto RGB", linear=True, target=target)
    return _to_prophoto(px, maxv, "sRGB", linear=False, target=target)


def _libraw(path: str, *, fast: bool, target: int | None) -> np.ndarray:
    import rawpy
    from spektrafilm.utils.raw_file_processor import _postprocess_params
    params, _, _ = _postprocess_params("as_shot", None, None)
    if fast:
        params["half_size"] = True
    with rawpy.imread(path) as raw:
        u16 = raw.postprocess(**params)
    return _to_prophoto(u16, 65535.0, "ACES2065-1", linear=True, target=target)


def _decode_raw(path: str, *, fast: bool, target: int | None) -> np.ndarray:
    """RAW -> linear ProPhoto. Tries, in order:

    1. LibRaw (most cameras).
    2. macOS Core Image RAW: Apple's decoder, which reads Nikon High Efficiency NEFs
       (Z6III, Zf, Z8, Z9, ...) and other formats LibRaw can't. Neutral settings,
       calibrated to match LibRaw's linear output within about 1.5%.
    3. Adobe DNG Converter, if installed (cameras Apple doesn't support yet, e.g. Nikon ZR):
       converts to a temporary DNG that LibRaw then reads.
    """
    import os
    errors = []
    try:
        return _libraw(path, fast=fast, target=target)
    except Exception as e:  # noqa: BLE001  (rawpy raises its own error classes)
        errors.append(f"LibRaw: {e}")
    import sys
    if sys.platform == "darwin":
        try:
            return _decode_coreimage(path, fast=fast, target=target)
        except Exception as e:  # noqa: BLE001
            errors.append(f"macOS RAW: {e}")
    conv = _dng_converter()
    if conv:
        try:
            return _decode_via_dng(conv, path, fast=fast, target=target)
        except Exception as e:  # noqa: BLE001
            errors.append(f"DNG Converter: {e}")
    else:
        errors.append("Adobe DNG Converter not installed")
    raise IOError(f"{os.path.basename(path)}: this camera's RAW format isn't readable here ("
                  + "; ".join(errors) + "). Installing the free Adobe DNG Converter adds support "
                  "for new cameras.")


def _decode_coreimage(path: str, *, fast: bool, target: int | None) -> np.ndarray:
    import Quartz
    from Foundation import NSURL
    f = Quartz.CIRAWFilter.filterWithImageURL_(NSURL.fileURLWithPath_(path))
    if f is None or f.nativeSize().width <= 0:
        raise IOError("camera not supported by this macOS version")
    # neutral, scene-linear decode (no Apple tone curve, sharpening, NR or exposure boost)
    f.setScaleFactor_(0.5 if fast else 1.0)   # 0.5 matches LibRaw's half_size import
    f.setBaselineExposure_(0.0)
    f.setExposure_(0.0)
    f.setBoostAmount_(0.0)
    f.setBoostShadowAmount_(0.0)
    f.setLocalToneMapAmount_(0.0)
    f.setGamutMappingEnabled_(False)
    f.setLensCorrectionEnabled_(False)
    f.setSharpnessAmount_(0.0)
    f.setLuminanceNoiseReductionAmount_(0.0)
    f.setColorNoiseReductionAmount_(0.0)
    img = f.outputImage()
    if img is None:
        raise IOError("macOS could not decode this file")
    ext = img.extent()
    x0, y0 = ext.origin.x, ext.origin.y
    W, H = int(ext.size.width), int(ext.size.height)
    cs = Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceExtendedLinearITUR_2020)
    ctx = Quartz.CIContext.contextWithOptions_({
        Quartz.kCIContextWorkingColorSpace: cs, Quartz.kCIContextOutputColorSpace: cs,
        Quartz.kCIContextCacheIntermediates: False})
    # render in row strips (~4 MP of float RGBA each) so a 45 MP frame never sits in memory twice
    fct = max(1, max(H, W) // target) if target else 1
    rows = max(fct, (4_000_000 // max(W, 1)) // fct * fct)
    out = np.empty((H // fct, W // fct, 3), np.float32)
    for r0 in range(0, (H // fct) * fct, rows):
        r1 = min(r0 + rows, (H // fct) * fct)
        n = r1 - r0
        buf = bytearray(W * n * 16)
        # Core Image's origin is bottom-left; bitmap row 0 is the top of the rect
        rect = Quartz.CGRectMake(x0, y0 + (H - r1), W, n)
        ctx.render_toBitmap_rowBytes_bounds_format_colorSpace_(img, buf, W * 16, rect, Quartz.kCIFormatRGBAf, cs)
        band = np.frombuffer(buf, np.float32).reshape(n, W, 4)[:, :(W // fct) * fct, :3]
        band = _to_prophoto(band, 1.0, "ITU-R BT.2020", linear=True, target=None)
        if fct > 1:
            band = band.reshape(n // fct, fct, W // fct, fct, 3).mean(axis=(1, 3), dtype=np.float32)
        out[r0 // fct:r1 // fct] = band
    return out


@lru_cache(maxsize=1)
def _dng_converter() -> str | None:
    """Path to the Adobe DNG Converter executable, or None."""
    import glob
    import os
    import subprocess
    exe = "Contents/MacOS/Adobe DNG Converter"
    cands = ["/Applications/Adobe DNG Converter.app", os.path.expanduser("~/Applications/Adobe DNG Converter.app")]
    try:
        found = subprocess.run(["mdfind", "kMDItemCFBundleIdentifier == 'com.adobe.DNGConverter'"],
                               capture_output=True, text=True, timeout=10).stdout.splitlines()
        cands += sorted(found, key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)
    except Exception:  # noqa: BLE001
        pass
    # copies bundled with other apps (e.g. Narrative Select)
    # (fixed depths: a recursive glob over Application Support takes minutes)
    base = os.path.expanduser("~/Library/Application Support")
    for depth in range(1, 5):
        cands += glob.glob(os.path.join(base, *(["*"] * depth), "Adobe DNG Converter.app"))
    for app in cands:
        p = os.path.join(app, exe)
        if os.access(p, os.X_OK):
            return p
    return None


def _decode_via_dng(conv: str, path: str, *, fast: bool, target: int | None) -> np.ndarray:
    import os
    import shutil
    import subprocess
    import tempfile
    tmp = tempfile.mkdtemp(prefix="spektra-dng-")
    try:
        subprocess.run([conv, "-c", "-p0", "-d", tmp, path], capture_output=True, timeout=300)
        dngs = [n for n in os.listdir(tmp) if n.lower().endswith(".dng")]
        if not dngs:
            raise IOError("conversion failed (camera too new for this DNG Converter version?)")
        return _libraw(os.path.join(tmp, dngs[0]), fast=fast, target=target)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _pil_space(im) -> str:
    icc = im.info.get("icc_profile") or b""
    if not icc:
        return "sRGB"
    try:
        import io as _io
        from PIL import ImageCms
        d = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(_io.BytesIO(icc))).lower()
    except Exception:
        return "sRGB"
    if "p3" in d:
        return "Display P3"
    if "adobe rgb" in d:
        return "Adobe RGB (1998)"
    if "prophoto" in d:
        return "ProPhoto RGB"
    return "sRGB"


@lru_cache(maxsize=16)
def _matrix_to_prophoto(space: str) -> np.ndarray:
    import colour
    m = colour.RGB_to_RGB(np.eye(3), input_colourspace=colour.RGB_COLOURSPACES[space],
                          output_colourspace=colour.RGB_COLOURSPACES["ProPhoto RGB"],
                          apply_cctf_decoding=False, apply_cctf_encoding=False)
    # rows of m are the images of the basis vectors, so pixel_rows @ m converts
    return np.ascontiguousarray(np.asarray(m, np.float64), dtype=np.float32)


def _eotf(x: np.ndarray, space: str) -> np.ndarray:
    """Display encoding -> linear, float32 in place where possible."""
    if space in ("sRGB", "Display P3"):
        lo = x <= 0.04045
        out = np.power((x + 0.055) / 1.055, 2.4, dtype=np.float32)
        out[lo] = x[lo] / 12.92
        return out
    if space == "Adobe RGB (1998)":
        return np.power(np.clip(x, 0, None), 2.19921875, dtype=np.float32)
    if space == "ProPhoto RGB":
        lo = x < 16 * (1 / 512)
        out = np.power(np.clip(x, 0, None), 1.8, dtype=np.float32)
        out[lo] = x[lo] / 16
        return out
    import colour
    return np.asarray(colour.RGB_COLOURSPACES[space].cctf_decoding(x), np.float32)


def _to_prophoto(px: np.ndarray, maxv: float, space: str, *, linear: bool, target: int | None) -> np.ndarray:
    """Integer/float pixels -> linear ProPhoto float32, in row strips (and box-downscaled if target)."""
    H, W = px.shape[:2]
    f = max(1, max(H, W) // target) if target else 1
    Ho, Wo = H // f, W // f
    M = _matrix_to_prophoto(space)
    out = np.empty((Ho, Wo, 3), np.float32)
    rows = max(f, (4_000_000 // max(W, 1)) // f * f)   # ~4 MP per strip
    for y0 in range(0, Ho * f, rows):
        y1 = min(y0 + rows, Ho * f)
        band = px[y0:y1, :Wo * f, :3].astype(np.float32) * np.float32(1.0 / maxv)
        if not linear:
            band = _eotf(np.clip(band, 0, 1), space)
        if f > 1:
            band = band.reshape((y1 - y0) // f, f, Wo, f, 3).mean(axis=(1, 3), dtype=np.float32)
        band = band @ M
        np.clip(band, 0, None, out=band)
        out[y0 // f:y1 // f] = band
    return out


def _decode_heif(path: str, target: int | None = None) -> np.ndarray:
    """HEIC/HEIF (iPhone, Fujifilm .hif, …) to linear ProPhoto.

    Keeps 10/12-bit precision, honours the embedded colour space (iPhones use Display P3),
    and lets libheif apply the stored rotation/mirroring.
    """
    import pillow_heif
    hf = pillow_heif.open_heif(path, convert_hdr_to_8bit=False)
    px = np.asarray(hf)
    if px.ndim == 2:
        px = px[..., None]
    if px.shape[2] < 3:
        px = np.repeat(px[..., :1], 3, axis=2)
    maxv = 65535.0 if px.dtype == np.uint16 else 255.0
    return _to_prophoto(px, maxv, _heif_colourspace(hf.info), linear=False, target=target)


def _heif_colourspace(info: dict) -> str:
    nclx = info.get("nclx_profile") or {}
    prim = nclx.get("color_primaries")
    desc = ""
    icc = info.get("icc_profile") or b""
    if icc:
        try:
            import io as _io
            from PIL import ImageCms
            desc = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(_io.BytesIO(icc)))
        except Exception:
            # ICC text tags are often UTF-16: search both encodings
            desc = icc.decode("latin-1") + icc.decode("utf-16-be", "ignore")
    d = desc.lower()
    if prim == 12 or "p3" in d:
        return "Display P3"
    if prim == 9 or "2020" in d:
        return "ITU-R BT.2020"
    if "adobe rgb" in d:
        return "Adobe RGB (1998)"
    return "sRGB"


def _orient(px: np.ndarray, o: int) -> np.ndarray:
    if o == 2:
        return px[:, ::-1]
    if o == 3:
        return px[::-1, ::-1]
    if o == 4:
        return px[::-1]
    if o == 5:
        return np.transpose(px, (1, 0, 2))
    if o == 6:
        return np.rot90(px, -1)
    if o == 7:
        return np.rot90(px, 1)[::-1]
    if o == 8:
        return np.rot90(px, 1)
    return px


def measure_auto_ev(lin: np.ndarray) -> float:
    from spektrafilm.utils.autoexposure import measure_autoexposure_ev
    small = resize_long(lin, 256)
    ev = float(measure_autoexposure_ev(small, "ProPhoto RGB", False, method="center_weighted"))
    return float(np.clip(ev, -10, 10)) if np.isfinite(ev) else 0.0


def halo_source(lin: np.ndarray) -> np.ndarray:
    """Low-res blurred copy used by the live halation approximation."""
    from scipy.ndimage import gaussian_filter
    small = resize_long(lin, max(64, max(lin.shape[:2]) // HALO_DOWNSCALE))
    sigma = HALO_SIGMA_FRAC * max(small.shape[:2])
    return gaussian_filter(small, sigma=(sigma, sigma, 0), mode="nearest").astype(np.float32)


# --------------------------------------------------------------------------
# render paths

def prepare_full(lin: np.ndarray, s: dict, auto_ev: float, long_edge: int | None = None) -> tuple[np.ndarray, float]:
    """Rotate, crop, resize and apply exposure/white balance: the input of the full simulation."""
    img, frac = apply_geometry(lin, s)
    if long_edge:
        img = resize_long(img, int(long_edge))
    return (img * scene_gains(s, auto_ev)[None, None, :]).astype(np.float32), frac


def needs_tiles(img: np.ndarray) -> bool:
    return img.shape[0] * img.shape[1] > TILE_MAX_PIXELS


def render_full(lin: np.ndarray, s: dict, auto_ev: float, long_edge: int | None = None) -> np.ndarray:
    """Full physical spektrafilm simulation. Returns display sRGB float in [0, 1]."""
    img, frac = prepare_full(lin, s, auto_ev, long_edge)
    if not needs_tiles(img):
        return finish(render_untiled(img, s, frac), s)
    return finish(_render_full_tiled(img, s, frac), s)


def render_untiled(img: np.ndarray, s: dict, frac: float) -> np.ndarray:
    from spektrafilm import Simulator
    out = Simulator(make_params(s, crop_long_frac=frac)).process(img.astype(np.float64))
    return np.clip(np.asarray(out, dtype=np.float32), 0.0, 1.0)


TILE_MAX_PIXELS = 3_400_000   # above this, simulate in tiles (spektrafilm peaks ~1 GB per MP)
TILE_CORE = 1536
TILE_PAD = 128                 # overlap: covers halation bounces + DIR-coupler diffusion tails
CAM_DIFF = "camera.diffusion_filter.active"
ENL_DIFF = "enlarger.diffusion_filter.active"


def tile_setup(img: np.ndarray, s: dict, frac: float) -> tuple[np.ndarray, np.ndarray | None, dict]:
    """Everything the tiles share: (padded input, enlarger-glow correction or None, plan).

    Every tile has the same size, and the film format is rescaled so each tile keeps the
    physical pixel size of the whole frame, so grain, halation and coupler diffusion match an
    untiled render while memory stays flat at any resolution.

    Diffusion filters glow across a large part of the frame, more than a tile overlap can cover:
    * the lens filter is applied to the whole frame first (spektrafilm's own PSF, in pixel units),
    * the enlarger filter's effect is measured on a whole-frame low-res render and added back.

    The plan is plain data, so tiles can be simulated in separate processes (``render_tile``).
    """
    from spektrafilm import Simulator
    H, W = img.shape[:2]
    T = TILE_CORE + 2 * TILE_PAD
    fmt_mm = FILM_FORMATS.get(str(s["format"]), FILM_FORMATS["35"])[1] * max(0.05, frac)
    pixel_um = fmt_mm * 1000.0 / max(H, W)
    adv = s.get("adv") or {}
    drop = []
    if adv.get(CAM_DIFF):
        from spektrafilm.model.diffusion import apply_diffusion_filter_um
        cam = make_params(s, crop_long_frac=frac).camera.diffusion_filter
        img = np.asarray(apply_diffusion_filter_um(img.astype(np.float64), cam, pixel_um), dtype=np.float32)
        drop.append(CAM_DIFF)
    enl_delta = None
    if adv.get(ENL_DIFF):
        lo = resize_long(img, 1600)
        lo_drop = tuple(drop)
        on = Simulator(make_params(s, crop_long_frac=frac, drop=lo_drop)).process(lo.astype(np.float64))
        off = Simulator(make_params(s, crop_long_frac=frac, drop=lo_drop + (ENL_DIFF,))).process(lo.astype(np.float64))
        enl_delta = (np.asarray(on, np.float32) - np.asarray(off, np.float32))
        drop.append(ENL_DIFF)
    ny, nx = -(-H // TILE_CORE), -(-W // TILE_CORE)
    padded = np.pad(img, ((TILE_PAD, ny * TILE_CORE - H + TILE_PAD), (TILE_PAD, nx * TILE_CORE - W + TILE_PAD), (0, 0)),
                    mode="reflect")
    plan = {"H": H, "W": W, "ny": ny, "nx": nx, "film_format_mm": pixel_um * T / 1000.0, "drop": drop}
    return padded, enl_delta, plan


_tile_sim: tuple[str, object] | None = None


def _tile_simulator(s: dict, plan: dict):
    """One Simulator per process, reused while the settings stay the same."""
    global _tile_sim
    from spektrafilm import Simulator
    key = json.dumps([s, plan["film_format_mm"], plan["drop"]], sort_keys=True, default=str)
    if _tile_sim is None or _tile_sim[0] != key:
        _tile_sim = (key, Simulator(make_params(s, film_format_mm=plan["film_format_mm"], drop=tuple(plan["drop"]))))
    return _tile_sim[1]


def render_tile(padded: np.ndarray, out: np.ndarray, s: dict, plan: dict, ty: int, tx: int) -> None:
    """Simulate one tile of ``padded`` and write its core into ``out`` (H x W x 3, may be a memmap)."""
    T = TILE_CORE + 2 * TILE_PAD
    y0, x0 = ty * TILE_CORE, tx * TILE_CORE
    tile = np.asarray(padded[y0:y0 + T, x0:x0 + T], dtype=np.float64)
    res = np.asarray(_tile_simulator(s, plan).process(tile), dtype=np.float32)
    core = res[TILE_PAD:TILE_PAD + TILE_CORE, TILE_PAD:TILE_PAD + TILE_CORE]
    h, w = min(TILE_CORE, plan["H"] - y0), min(TILE_CORE, plan["W"] - x0)
    out[y0:y0 + h, x0:x0 + w] = core[:h, :w]


def tile_assemble(out: np.ndarray, enl_delta: np.ndarray | None) -> np.ndarray:
    if enl_delta is not None:
        from skimage.transform import resize
        H, W = out.shape[:2]
        out = out + resize(enl_delta, (H, W), order=1, preserve_range=True, anti_aliasing=False).astype(np.float32)
    return np.clip(out, 0.0, 1.0)


def _render_full_tiled(img: np.ndarray, s: dict, frac: float) -> np.ndarray:
    """Run the full simulation tile by tile in this process (exports spread the tiles over many processes)."""
    padded, enl_delta, plan = tile_setup(img, s, frac)
    out = np.empty((plan["H"], plan["W"], 3), np.float32)
    for ty in range(plan["ny"]):
        for tx in range(plan["nx"]):
            render_tile(padded, out, s, plan, ty, tx)
    return tile_assemble(out, enl_delta)


def render_fast(lin: np.ndarray, s: dict, auto_ev: float, long_edge: int | None = None,
                effects: bool = True, seed: int = 0) -> np.ndarray:
    """LUT render with grain/halation approximations (same model as the GPU preview)."""
    from scipy.ndimage import gaussian_filter
    img, frac = apply_geometry(lin, s)
    if long_edge:
        img = resize_long(img, int(long_edge))
    gains = scene_gains(s, auto_ev)
    _, lut = bake_lut(s)
    if effects and float(s["halation"]) > 0:
        sigma = HALO_SIGMA_FRAC * max(img.shape[:2]) / max(frac, 0.05)
        blur = gaussian_filter(img, sigma=(sigma, sigma, 0), mode="nearest")
        strength = np.array([0.06, 0.018, 0.0], np.float32) * float(s["halation"])
        img = img * (1 - strength) + blur * strength
    if effects:
        img = _approx_diffusion(img, s, frac)
    out = apply_lut(img, lut, gains)
    if effects and s["grain"]:
        out = _approx_grain(out, s, frac, seed)
    return finish(out, s)


def _approx_diffusion(img: np.ndarray, s: dict, frac: float) -> np.ndarray:
    """Mist/bloom approximation matching the GPU preview (lens: glow; enlarger: shadow glow)."""
    from scipy.ndimage import gaussian_filter
    for which in ("camera", "enlarger"):
        k, sig = diffusion_approx(s, which)
        if k <= 0:
            continue
        sigma = sig * max(img.shape[:2]) / max(frac, 0.05)
        blur = gaussian_filter(img, sigma=(sigma, sigma, 0), mode="nearest")
        if which == "camera":
            img = img * (1 - k) + blur * k
        else:  # light through the negative ~ 1/scene: spread it, so print shadows glow
            img = 1.0 / ((1 - k) / np.maximum(img, 1e-6) + k / np.maximum(blur, 1e-6))
    return img.astype(np.float32)


def grain_amp(s: dict) -> float:
    fmt_mm = FILM_FORMATS.get(str(s["format"]), FILM_FORMATS["35"])[1]
    iso = film_iso(s["film"])
    return 0.045 * math.sqrt(iso / 400.0) * math.sqrt(float(s["grain_size"])) * (36.0 / fmt_mm)


def _approx_grain(out: np.ndarray, s: dict, frac: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    h, w = out.shape[:2]
    # grain "cells" across the long edge of the (cropped) frame
    cells = 4200.0 * frac
    px_per_cell = max(h, w) / cells
    amp = grain_amp(s) * min(1.0, math.sqrt(max(px_per_cell, 1e-3)))
    common = rng.standard_normal((h, w), dtype=np.float32)
    per = rng.standard_normal((h, w, 3), dtype=np.float32)
    n = 0.75 * common[..., None] + 0.45 * per
    bell = 4.0 * out * (1.0 - out)
    return np.clip(out + amp * n * (0.25 + 0.75 * bell), 0.0, 1.0)


def render_thumb(lin_small: np.ndarray, s: dict, auto_ev: float) -> np.ndarray:
    return render_fast(lin_small, s, auto_ev, effects=False)


# --------------------------------------------------------------------------
# AI remove (LaMa inpainting, runs locally via onnxruntime)

# the model stays inside the .app; updates only replace the code, so boot.py says where it is
LAMA_PATH = os.path.join(os.environ.get("SPEKTRA_MODELS") or
                         os.path.join(os.path.dirname(os.path.abspath(__file__)), "models"), "lama_fp32.onnx")
LAMA_SIZE = 512
_lama = None
_lama_lock = threading.Lock()


def _clean_heal(heal) -> list:
    out = []
    if not isinstance(heal, list):
        return out
    for st in heal:
        try:
            pts = [[float(np.clip(p[0], -0.1, 1.1)), float(np.clip(p[1], -0.1, 1.1))] for p in st["pts"]][:4000]
            r = float(np.clip(st["r"], 0.0005, 0.5))
        except Exception:
            continue
        if not pts:
            continue
        e = {"pts": pts, "r": r}
        if st.get("type") == "gen":  # generative fill: keeps the chosen Gemini result
            try:
                e.update(type="gen", prompt=str(st.get("prompt", ""))[:500],
                         box=[float(v) for v in st["box"]][:4], scale=float(st["scale"]),
                         asset=str(st["asset"]), model=str(st.get("model", ""))[:80])
            except Exception:
                continue
            if not os.path.isfile(e["asset"]):
                continue
        out.append(e)
    return out


def heal_hash(heal: list) -> str:
    return hashlib.sha1(json.dumps(heal, sort_keys=True).encode()).hexdigest()[:12]


def _lama_session():
    global _lama
    with _lama_lock:
        if _lama is None:
            import onnxruntime as ort
            if not os.path.exists(LAMA_PATH):
                raise RuntimeError("AI model missing: models/lama_fp32.onnx (relaunch the app to download it)")
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            _lama = ort.InferenceSession(LAMA_PATH, sess_options=opts, providers=["CPUExecutionProvider"])
        return _lama


def _stroke_mask(stroke: dict, H: int, W: int):
    from PIL import Image, ImageDraw
    rp = max(1.0, stroke["r"] * max(H, W))
    pts = [(u * W, v * H) for u, v in stroke["pts"]]
    m = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(m)
    if len(pts) > 1:
        d.line(pts, fill=255, width=max(1, int(round(2 * rp))), joint="curve")
    for x, y in pts:
        d.ellipse([x - rp, y - rp, x + rp, y + rp], fill=255)
    return np.asarray(m) > 127, rp


def _resize(a: np.ndarray, h: int, w: int, order: int = 1) -> np.ndarray:
    from skimage.transform import resize
    return resize(a, (h, w) + a.shape[2:], order=order, preserve_range=True,
                  anti_aliasing=(order > 0 and (a.shape[0] > h or a.shape[1] > w))).astype(np.float32)


def apply_heal(lin: np.ndarray, heal: list) -> np.ndarray:
    """Remove the painted regions with LaMa, on the linear scene image (before the film simulation)."""
    from scipy.ndimage import binary_dilation, gaussian_filter
    heal = _clean_heal(heal)
    if not heal:
        return lin
    sess = _lama_session() if any(st.get("type") != "gen" for st in heal) else None
    out = np.array(lin, dtype=np.float32, copy=True)
    H, W = out.shape[:2]
    for stroke in heal:
        if stroke.get("type") == "gen":
            _apply_gen(out, stroke)
            continue
        mask, rp = _stroke_mask(stroke, H, W)
        ys, xs = np.nonzero(mask)
        if not len(ys):
            continue
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        bw, bh = x1 - x0, y1 - y0
        # square context window around the stroke (LaMa needs surroundings to fill from)
        side = int(max(max(bw, bh) * 2.6, 0.12 * max(H, W), 96))
        bxw, bxh = min(W, max(side, int(bw * 1.3))), min(H, max(side, int(bh * 1.3)))
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        X0 = int(np.clip(cx - bxw // 2, 0, W - bxw)); Y0 = int(np.clip(cy - bxh // 2, 0, H - bxh))
        crop = out[Y0:Y0 + bxh, X0:X0 + bxw]
        m = mask[Y0:Y0 + bxh, X0:X0 + bxw]
        grow = int(round(0.15 * rp + 2))
        m_model = binary_dilation(m, iterations=max(1, grow))
        known = crop[~m_model]
        scale = float(np.percentile(known.max(axis=-1), 99.5)) if known.size else float(crop.max())
        scale = max(scale, 1e-4) / 0.95
        enc = np.clip(crop / scale, 0, 1) ** (1 / 2.2)
        enc_s = _resize(enc, LAMA_SIZE, LAMA_SIZE)
        m_s = _resize(m_model.astype(np.float32), LAMA_SIZE, LAMA_SIZE, order=0) > 0.5
        m_s = binary_dilation(m_s, iterations=2)
        res = sess.run(None, {"image": np.transpose(enc_s, (2, 0, 1))[None].astype(np.float32),
                              "mask": m_s[None, None].astype(np.float32)})[0][0]
        res = np.transpose(np.clip(res / 255.0, 0, 1), (1, 2, 0)).astype(np.float32)
        fill = _resize(res, bxh, bxw) ** 2.2 * scale
        alpha = gaussian_filter(binary_dilation(m, iterations=max(1, int(0.08 * rp + 1))).astype(np.float32),
                                sigma=0.1 * rp + 0.8)
        alpha = np.clip(alpha * 1.25, 0, 1)[..., None]
        out[Y0:Y0 + bxh, X0:X0 + bxw] = crop * (1 - alpha) + fill * alpha
    return out


# --------------------------------------------------------------------------
# generative fill (Gemini). The generated square is saved as an asset; this places it.

GEN_SIZE = 1024
_P2S = np.array([[2.0341, -0.7276, -0.3065], [-0.2288, 1.2317, -0.0029], [-0.0086, -0.1533, 1.1619]], np.float32)
_S2P = np.linalg.inv(_P2S).astype(np.float32)


def _srgb_oetf(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1 / 2.4) - 0.055)


def _srgb_eotf(y):
    y = np.clip(y, 0, 1)
    return np.where(y <= 0.04045, y / 12.92, np.power((y + 0.055) / 1.055, 2.4))


def gen_box(stroke: dict, H: int, W: int) -> list[float]:
    """Square context window (normalized x, y, w, h) around a stroke, for generation."""
    mask, rp = _stroke_mask(stroke, H, W)
    ys, xs = np.nonzero(mask)
    if not len(ys):
        raise ValueError("empty selection")
    bw, bh = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
    side = int(min(max(max(bw, bh) * 2.0, 0.25 * max(H, W), 256), min(H, W)))
    cx, cy = (xs.min() + xs.max()) // 2, (ys.min() + ys.max()) // 2
    x0 = int(np.clip(cx - side // 2, 0, W - side)); y0 = int(np.clip(cy - side // 2, 0, H - side))
    return [x0 / W, y0 / H, side / W, side / H]


def _box_px(box, H, W):
    x0, y0 = int(round(box[0] * W)), int(round(box[1] * H))
    w, h = max(1, int(round(box[2] * W))), max(1, int(round(box[3] * H)))
    return x0, y0, min(w, W - x0), min(h, H - y0)


def gen_inputs(lin: np.ndarray, stroke: dict, box: list[float]):
    """(photo PNG, mask PNG, scale) to send to Gemini, from the linear image."""
    from PIL import Image
    from scipy.ndimage import binary_dilation
    H, W = lin.shape[:2]
    x0, y0, w, h = _box_px(box, H, W)
    crop = lin[y0:y0 + h, x0:x0 + w]
    mask, rp = _stroke_mask(stroke, H, W)
    m = binary_dilation(mask[y0:y0 + h, x0:x0 + w], iterations=max(1, int(0.1 * rp + 2)))
    srgb = np.clip(crop @ _P2S.T, 0, None)
    known = srgb[~m] if (~m).any() else srgb.reshape(-1, 3)
    lum = known @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    # expose so the photo looks natural to the model (mid-grey ~0.18 → ~0.46)
    scale = max(float(np.percentile(lum, 50)) / 0.18 if lum.size else 1.0, 1e-5)
    scale = max(scale, float(np.percentile(known.max(axis=-1), 99.7)) / 1.6 if known.size else scale)
    enc = _srgb_oetf(srgb / scale)
    img = Image.fromarray((enc * 255 + 0.5).astype(np.uint8)).resize((GEN_SIZE, GEN_SIZE), Image.LANCZOS)
    mimg = Image.fromarray((m * 255).astype(np.uint8)).resize((GEN_SIZE, GEN_SIZE), Image.NEAREST)
    import io as _io
    a, b = _io.BytesIO(), _io.BytesIO()
    img.save(a, "PNG"); mimg.save(b, "PNG")
    return a.getvalue(), b.getvalue(), scale


def _apply_gen(out: np.ndarray, st: dict) -> None:
    from PIL import Image
    from scipy.ndimage import binary_dilation, gaussian_filter
    H, W = out.shape[:2]
    x0, y0, w, h = _box_px(st["box"], H, W)
    crop = out[y0:y0 + h, x0:x0 + w]
    im = Image.open(st["asset"]).convert("RGB").resize((w, h), Image.LANCZOS)
    fill = (_srgb_eotf(np.asarray(im, np.float32) / 255.0) * st["scale"]) @ _S2P.T
    mask, rp = _stroke_mask(st, H, W)
    m = mask[y0:y0 + h, x0:x0 + w]
    # colour-match the generated pixels to the photo in a ring just outside the selection
    ring = binary_dilation(m, iterations=max(2, int(0.35 * rp + 3))) & ~binary_dilation(m, iterations=max(1, int(0.12 * rp + 1)))
    if ring.sum() > 50:
        g = np.median(crop[ring], axis=0) / np.maximum(np.median(fill[ring], axis=0), 1e-6)
        fill *= np.clip(g, 0.6, 1.6)[None, None, :]
    alpha = gaussian_filter(binary_dilation(m, iterations=max(1, int(0.08 * rp + 1))).astype(np.float32),
                            sigma=0.1 * rp + 0.8)
    alpha = np.clip(alpha * 1.25, 0, 1)[..., None]
    out[y0:y0 + h, x0:x0 + w] = crop * (1 - alpha) + np.clip(fill, 0, None) * alpha


def to_uint8(rgb: np.ndarray) -> np.ndarray:
    return (np.clip(rgb, 0, 1) * 255.0 + 0.5).astype(np.uint8)
