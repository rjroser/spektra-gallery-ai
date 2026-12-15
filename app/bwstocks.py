"""Black & white film stocks for Spektra Gallery.

spektrafilm's released engine (0.3.4) only runs 3-channel colour profiles. The B&W profiles
(Kodak Double-X 5222, Tri-X Reversal 7266, Print Film 2302) come from spektrafilm's development
branch as 1-channel profiles with several development times. This module turns each into a
profile the 0.3.4 engine can run, and registers them alongside the bundled stocks:

* one development time is picked per variant (soft / normal / push),
* the panchromatic sensitivity and density curve are copied to all three layers, so every
  layer is exposed and developed identically,
* only the first layer carries the (spectrally flat) silver density, so the image is neutral
  and the grain is single-layer B&W grain rather than an average of three colour layers,
* the sub-layer curves are rescaled to sum exactly to the density curve (the grain model
  rebuilds density from them; without this the grain shifted brightness by up to 1.5 stops).

The source profiles in bw_profiles/source are © Andrea Volpato, CC BY-SA 4.0; see
bw_profiles/SPEKTRAFILM_LICENSE.txt and bw_profiles/CHANGELOG.txt.
"""
from __future__ import annotations

import copy
import json
import os
from functools import lru_cache

import numpy as np

SOURCE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bw_profiles", "source")

# id: (source file, development time in minutes, display name, ISO used for grain, target print)
VARIANTS = {
    "bw_doublex_normal": ("kodak_doublex", 6.5, "Kodak Double-X 5222", 250, "bw_print_2302_normal"),
    "bw_doublex_soft":   ("kodak_doublex", 5.0, "Kodak Double-X 5222 · soft (5 min dev)", 250, "bw_print_2302_normal"),
    "bw_doublex_push1":  ("kodak_doublex", 9.0, "Kodak Double-X 5222 · push +1 (9 min dev)", 320, "bw_print_2302_normal"),
    "bw_doublex_push2":  ("kodak_doublex", 12.0, "Kodak Double-X 5222 · push +2 (12 min dev)", 400, "bw_print_2302_normal"),
    "bw_trix_reversal":  ("kodak_trix", None, "Kodak Tri-X Reversal 7266", 200, None),
    "bw_print_2302_normal": ("kodak_2302", 5.0, "Kodak 2302 B&W print film", None, None),
    "bw_print_2302_soft":   ("kodak_2302", 2.0, "Kodak 2302 B&W print film · soft (2 min dev)", None, None),
    "bw_print_2302_hard":   ("kodak_2302", 9.0, "Kodak 2302 B&W print film · hard (9 min dev)", None, None),
}
IDS = frozenset(VARIANTS)
ISO = {k: v[3] for k, v in VARIANTS.items() if v[3]}


@lru_cache(maxsize=None)
def _source(name: str) -> dict:
    with open(os.path.join(SOURCE_DIR, name + ".json")) as f:
        return json.load(f)


def convert(stock: str) -> dict:
    """Profile payload (spektrafilm 0.3.4 layout) for one B&W variant."""
    src, dev_time, name, _iso, target_print = VARIANTS[stock]
    d = _source(src)
    data, info = d["data"], dict(d["info"])
    times = data.get("development_time")
    times = times if isinstance(times, list) else [times]
    n = len(times)
    i = 0 if dev_time is None else int(np.argmin(np.abs(np.asarray(times, float) - dev_time)))

    def col(a):
        a = np.asarray(a, float)
        return a[..., i] if (n > 1 and a.shape[-1] == n) else a[..., 0]

    curves = col(data["density_curves"])                                   # (exposure,)
    layers = col(data["density_curves_layers"])                            # (exposure, sublayer)
    tot = layers.sum(1, keepdims=True)
    safe = np.where(tot > 1e-9, tot, 1.0)
    layers = np.where(tot > 1e-9, layers * (curves[:, None] / safe), curves[:, None] / layers.shape[1])
    base = col(data["base_density"])                                       # (wavelength,)
    log_sens = np.nan_to_num(np.asarray(data["log_sensitivity"], float)[:, 0], nan=-10.0)
    n_wl = len(data["wavelengths"])
    channel_density = np.zeros((n_wl, 3))
    channel_density[:, 0] = 1.0                                            # neutral silver, one layer

    m = data["density_curves_model"]

    def row(k):
        v = np.asarray(m[k], float)
        v = v[i] if (n > 1 and v.shape[0] == n) else v[0]
        return [v.tolist()] * 3

    mid = float(np.interp(0.0, np.asarray(data["log_exposure"], float), curves))
    info.update(stock=stock, name=name, target_print=target_print)
    return {
        "metadata": d["metadata"],
        "info": info,  # keeps channel_model="bw"
        "data": {
            "wavelengths": data["wavelengths"],
            "log_sensitivity": np.tile(log_sens[:, None], (1, 3)).tolist(),
            "channel_density": channel_density.tolist(),
            "base_density": base.tolist(),
            "midscale_neutral_density": (base + mid).tolist(),
            "log_exposure": data["log_exposure"],
            "density_curves": np.tile(curves[:, None], (1, 3)).tolist(),
            "density_curves_layers": np.repeat(layers[:, :, None], 3, axis=2).tolist(),
            "density_curves_model": {"model_type": m["model_type"], "centers": row("centers"),
                                     "amplitudes": row("amplitudes"), "sigmas": row("sigmas")},
            "hanatos2025_adaptation_window_params": [float("nan")] * 4,
            "hanatos2025_adaptation_surface_params": np.full((3, 15), np.nan).tolist(),
        },
    }


@lru_cache(maxsize=None)
def _profile(stock: str):
    from spektrafilm.profiles.io import profile_from_dict
    return profile_from_dict(convert(stock))


_registered = False


def register() -> None:
    """Make spektrafilm's profile loader (and everything that imported it) know the B&W stocks."""
    global _registered
    if _registered:
        return
    import spektrafilm
    import spektrafilm.profiles.io as pio
    import spektrafilm.runtime as rt
    import spektrafilm.runtime.params_builder as pb
    orig_load, orig_list = pio.load_profile, pio.list_profiles

    def load_profile(stock):
        if stock in IDS:
            return copy.deepcopy(_profile(stock))
        return orig_load(stock)

    def list_profiles():
        return sorted(set(orig_list()) | IDS)

    for mod in (pio, pb, rt, spektrafilm):
        if hasattr(mod, "load_profile"):
            mod.load_profile = load_profile
    pio.load_processed_profile = load_profile
    pio.list_profiles = list_profiles
    _registered = True


def is_bw(stock: str) -> bool:
    return stock in IDS
