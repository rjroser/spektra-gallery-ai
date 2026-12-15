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


def export_one(src: str, settings: dict, auto_ev: float, out_path: str, opts: dict) -> dict:
    import contextlib
    import engine
    from spektrafilm.utils.io import save_image_oiio
    t = time.time()
    s = engine.normalize_settings(settings)
    long_edge = opts.get("long_edge") or None
    with contextlib.redirect_stdout(io.StringIO()):
        lin = engine.decode(src, fast=False)
        if s.get("heal"):
            lin = engine.apply_heal(lin, s["heal"])  # AI removals at full resolution
        if opts.get("mode") == "fast":
            out = engine.render_fast(lin, s, auto_ev, long_edge=long_edge, effects=True, seed=hash(out_path) & 0xFFFF)
        else:
            out = engine.render_full(lin, s, auto_ev, long_edge=long_edge)
    del lin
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
    return {"path": out_path, "seconds": round(time.time() - t, 1), "w": int(out.shape[1]), "h": int(out.shape[0])}


def _srgb_icc() -> bytes | None:
    try:
        from spektrafilm.utils.io import _load_icc_profile
        return _load_icc_profile("sRGB", True)
    except Exception:
        return None
