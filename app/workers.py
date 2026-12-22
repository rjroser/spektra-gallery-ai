"""Functions executed in worker processes (import, accurate preview, export)."""
from __future__ import annotations

import io
import os
import time
import warnings

import numpy as np

warnings.filterwarnings("ignore")


def init_worker(parent_pid: int) -> None:
    """Exit if the app goes away (force-quit, crash), so workers never linger and hold memory."""
    import threading

    def watch():
        while True:
            time.sleep(2)
            if os.getppid() != parent_pid:
                os._exit(0)
    threading.Thread(target=watch, daemon=True).start()


def warmup() -> bool:
    import contextlib
    import engine
    s = engine.normalize_settings({})
    img = np.full((48, 72, 3), 0.18, np.float32)
    with contextlib.redirect_stdout(io.StringIO()):
        engine.render_full(img, s, 0.0)
    return True


def import_one(src: str, cache_prefix: str) -> dict:
    import contextlib
    import engine
    t = time.time()
    with contextlib.redirect_stdout(io.StringIO()):
        lin = engine.decode(src, fast=True)
    full_h, full_w = lin.shape[:2]
    prev = engine.resize_long(lin, engine.PREVIEW_LONG)
    del lin
    thumb = engine.resize_long(prev, engine.THUMB_LONG)
    halo = engine.halo_source(prev)
    np.save(cache_prefix + "_preview.npy", prev.astype(np.float16))
    np.save(cache_prefix + "_thumb.npy", thumb.astype(np.float32))
    np.save(cache_prefix + "_halo.npy", halo.astype(np.float16))
    auto_ev = engine.measure_auto_ev(prev)
    return {"w": int(prev.shape[1]), "h": int(prev.shape[0]), "src_w": int(full_w), "src_h": int(full_h),
            "auto_ev": auto_ev, "import_s": round(time.time() - t, 2)}


def accurate_preview(preview_path: str, settings: dict, auto_ev: float, long_edge: int) -> bytes:
    import contextlib
    from PIL import Image
    import engine
    lin = np.load(preview_path).astype(np.float32)
    with contextlib.redirect_stdout(io.StringIO()):
        out = engine.render_full(lin, engine.normalize_settings(settings), auto_ev, long_edge=long_edge)
    buf = io.BytesIO()
    Image.fromarray(engine.to_uint8(out)).save(buf, "JPEG", quality=93, subsampling=0)
    return buf.getvalue()


def noise_view(src: str, full_path: str, settings: dict, auto_ev: float, u: float, v: float,
               size: tuple[int, int]) -> dict:
    """A piece of the photo at full resolution, before and after noise reduction (JPEGs), with its film colors.

    The decoded photo is kept in ``full_path`` so looking at another spot is quick. (u, v): the center, 0..1."""
    import contextlib
    from PIL import Image
    import denoise
    import engine
    s = engine.normalize_settings(settings)
    with contextlib.redirect_stdout(io.StringIO()):
        if not os.path.exists(full_path):
            tmp = f"{full_path}.{os.getpid()}.tmp"
            with open(tmp, "wb") as f:
                np.save(f, engine.decode(src, fast=False).astype(np.float16))
            os.replace(tmp, full_path)
        full = np.load(full_path, mmap_mode="r")
        H, W = full.shape[:2]
        turned = s["rotate"] % 2
        w, h = (min(size[1], W), min(size[0], H)) if turned else (min(size[0], W), min(size[1], H))
        x0, y0 = int(np.clip(u * W - w / 2, 0, W - w)), int(np.clip(v * H - h / 2, 0, H - h))
        pad = 64
        Y0, X0 = max(0, y0 - pad), max(0, x0 - pad)
        area = np.array(full[Y0:y0 + h + pad, X0:x0 + w + pad], np.float32)
        area_nr = denoise.apply(area, s)
        look = {**s, "crop": [0, 0, 1, 1]}
        out = []
        for im in (area, area_nr):
            im = im[y0 - Y0:y0 - Y0 + h, x0 - X0:x0 - X0 + w]
            buf = io.BytesIO()
            Image.fromarray(engine.to_uint8(engine.render_fast(im, look, auto_ev, effects=False))).save(
                buf, "JPEG", quality=95, subsampling=0)
            out.append(buf.getvalue())
    return {"before": out[0], "after": out[1], "u": (x0 + w / 2) / W, "v": (y0 + h / 2) / H,
            "w": w / W, "h": h / H}


def export_one(src: str, settings: dict, auto_ev: float, out_path: str, opts: dict) -> dict:
    """Export one photo in this process (exports use export_prepare/export_tile/export_finish instead)."""
    r = export_prepare(src, settings, auto_ev, out_path, opts, None)
    return r["done"]


# A full-resolution full-simulation export runs in three steps, so one photo can use every core:
#   export_prepare  decode, AI removals, noise reduction, crop, lens glow; writes the padded image to tmp_dir
#   export_tile     simulates one tile (many run at once, in different processes)
#   export_finish   puts the tiles together and saves the file
# Smaller exports (and Fast mode) finish in export_prepare.

def export_prepare(src: str, settings: dict, auto_ev: float, out_path: str, opts: dict,
                   tmp_dir: str | None) -> dict:
    import contextlib
    import denoise
    import engine
    s = engine.normalize_settings(settings)
    long_edge = opts.get("long_edge") or None
    with contextlib.redirect_stdout(io.StringIO()):
        lin = engine.decode(src, fast=False)
        if s.get("heal"):
            lin = engine.apply_heal(lin, s["heal"])  # AI removals at full resolution
        lin = denoise.apply(lin, s)
        if opts.get("mode") == "fast":
            out = engine.render_fast(lin, s, auto_ev, long_edge=long_edge, effects=True, seed=hash(out_path) & 0xFFFF)
            del lin
            return {"done": _save(out, out_path, opts)}
        img, frac = engine.prepare_full(lin, s, auto_ev, long_edge)
        del lin
        if not engine.needs_tiles(img):
            out = engine.finish(engine.render_untiled(img, s, frac), s)
            return {"done": _save(out, out_path, opts)}
        if tmp_dir is None:
            out = engine.finish(engine._render_full_tiled(img, s, frac), s)
            return {"done": _save(out, out_path, opts)}
        padded, enl_delta, plan = engine.tile_setup(img, s, frac)
    del img
    os.makedirs(tmp_dir, exist_ok=True)
    np.save(os.path.join(tmp_dir, "in.npy"), padded)
    del padded
    if enl_delta is not None:
        np.save(os.path.join(tmp_dir, "glow.npy"), enl_delta)
    np.lib.format.open_memmap(os.path.join(tmp_dir, "out.npy"), mode="w+", dtype=np.float32,
                              shape=(plan["H"], plan["W"], 3)).flush()
    return {"plan": plan, "tiles": [(ty, tx) for ty in range(plan["ny"]) for tx in range(plan["nx"])]}


def export_tile(tmp_dir: str, settings: dict, plan: dict, ty: int, tx: int) -> None:
    import contextlib
    import engine
    s = engine.normalize_settings(settings)
    padded = np.load(os.path.join(tmp_dir, "in.npy"), mmap_mode="r")
    out = np.load(os.path.join(tmp_dir, "out.npy"), mmap_mode="r+")
    with contextlib.redirect_stdout(io.StringIO()):
        engine.render_tile(padded, out, s, plan, ty, tx)
    out.flush()
    del out, padded


def export_finish(tmp_dir: str, settings: dict, out_path: str, opts: dict) -> dict:
    import engine
    s = engine.normalize_settings(settings)
    out = np.load(os.path.join(tmp_dir, "out.npy"))
    glow = os.path.join(tmp_dir, "glow.npy")
    out = engine.finish(engine.tile_assemble(out, np.load(glow) if os.path.exists(glow) else None), s)
    return _save(out, out_path, opts)


def _save(out: np.ndarray, out_path: str, opts: dict) -> dict:
    import contextlib
    import engine
    from spektrafilm.utils.io import save_image_oiio
    fmt = opts.get("format", "jpg")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    if fmt == "jpg":
        from PIL import Image
        icc = _srgb_icc()
        Image.fromarray(engine.to_uint8(out)).save(out_path, "JPEG", quality=int(opts.get("quality", 92)),
                                                   subsampling=0, icc_profile=icc)
    else:
        with contextlib.redirect_stdout(io.StringIO()):
            save_image_oiio(out_path, out.astype(np.float32), bit_depth=16 if fmt == "tif16" else 8,
                            color_space="sRGB", cctf_encoding=True)
    return {"path": out_path, "w": int(out.shape[1]), "h": int(out.shape[0])}


def _srgb_icc() -> bytes | None:
    try:
        from spektrafilm.utils.io import _load_icc_profile
        return _load_icc_profile("sRGB", True)
    except Exception:
        return None
