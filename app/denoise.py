"""Noise reduction, on the linear photo before the film simulation (so film grain is added afterwards).

* AI denoise: a small neural network trained on real camera noise (see denoise_models/LICENSES.txt),
  run on this computer with the onnxruntime already in the app.
* Manual: luminance and color sliders, using wavelets with the noise measured from the photo itself.

Everything works in tiles, so a 45 MP photo needs little more memory than the photo itself.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading

import numpy as np
from numba import njit, prange

MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "denoise_models", "denoise.onnx")
KEYS = ("nr_ai", "nr_ai_amount", "nr_luma", "nr_detail", "nr_color")
AI_VERSION = 1            # raise when the AI result changes, so cached previews are rebuilt
TILE = 512                # fixed by the model
PAD = 40                  # each tile sees this much of its neighbours
FADE = 8                  # and fades into them over twice this much
CORE = TILE - 2 * PAD
AI_COLOR = 25.0           # color slider value always used together with AI denoise
LEVEL = 0.06              # the photo is scaled to this average brightness, about what the network was trained on

_to_prophoto = None       # linear Rec. 2020 (what the network works in) to ProPhoto


def params(s: dict | None) -> dict:
    """The noise reduction settings alone, cleaned up."""
    s = s or {}

    def num(k, default):
        try:
            v = float(s.get(k, default))
        except (TypeError, ValueError):
            return default
        return min(100.0, max(0.0, v)) if np.isfinite(v) else default
    return {"nr_ai": bool(s.get("nr_ai", False)), "nr_ai_amount": num("nr_ai_amount", 80.0),
            "nr_luma": num("nr_luma", 0.0), "nr_detail": num("nr_detail", 50.0), "nr_color": num("nr_color", 0.0)}


def active(s: dict | None) -> bool:
    p = params(s)
    return p["nr_ai"] or p["nr_luma"] > 0 or p["nr_color"] > 0


def key(s: dict | None) -> str:
    """Identifies the result of these settings ("" when noise reduction is off)."""
    p = params(s)
    if not active(p):
        return ""
    if not p["nr_ai"]:
        p["nr_ai_amount"] = 0
    if not p["nr_luma"]:
        p["nr_detail"] = 0
    return hashlib.sha1(json.dumps([AI_VERSION, p], sort_keys=True).encode()).hexdigest()[:12]


def apply(lin: np.ndarray, s: dict | None, ai: np.ndarray | None = None) -> np.ndarray:
    """Denoise a linear ProPhoto image. ``ai``: the finished ``ai_denoise(lin)``, if it is already known."""
    p = params(s)
    if not active(p):
        return lin
    out = lin
    if p["nr_ai"]:
        ai = _keep_brightness(lin, ai_denoise(lin) if ai is None else ai.copy())
        out = _blend(lin, ai, p["nr_ai_amount"] / 100.0)
        del ai
    # after AI, a light color clean-up as well: in very dark, strongly colored areas it leaves faint dots
    color = max(p["nr_color"], AI_COLOR) if p["nr_ai"] else p["nr_color"]
    if p["nr_luma"] > 0 or color > 0:
        out = _keep_brightness(out, manual(out, p["nr_luma"], p["nr_detail"], color))
    return out


def warmup() -> None:
    apply(np.full((TILE, TILE, 3), 0.18, np.float32), {"nr_ai": True, "nr_luma": 50, "nr_color": 50})


@njit(parallel=True, fastmath=True, cache=True)
def _blend(lin, ai, amount):
    """All of the color noise goes; the amount sets how much of the brightness noise stays."""
    h, w, _ = lin.shape
    out = np.empty((h, w, 3), np.float32)
    for y in prange(h):
        for x in range(w):
            a = 0.25 * ai[y, x, 0] + 0.5 * ai[y, x, 1] + 0.25 * ai[y, x, 2]
            n = 0.25 * lin[y, x, 0] + 0.5 * lin[y, x, 1] + 0.25 * lin[y, x, 2]
            k = 1.0 + (1.0 - amount) * (n - a) / max(a, 1e-7)
            k = min(max(k, 0.0), 8.0)
            for c in range(3):
                out[y, x, c] = ai[y, x, c] * k
    return out


# --------------------------------------------------------------------------
# AI

_session = None
_session_lock = threading.Lock()


def _perf_cores() -> int:
    try:
        return max(1, int(subprocess.run(["sysctl", "-n", "hw.perflevel0.physicalcpu"], capture_output=True, text=True,
                                         timeout=5).stdout))
    except Exception:  # noqa: BLE001  (not an Apple chip)
        return max(1, (os.cpu_count() or 2) // 2) if sys.platform == "darwin" else (os.cpu_count() or 2)


def _get_session():
    global _session
    with _session_lock:
        if _session is None:
            _session = _gpu_session() or _cpu_session()
        return _session


def _options():
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.log_severity_level = 3
    opts.intra_op_num_threads = _perf_cores()
    opts.enable_cpu_mem_arena = False       # give the memory back between photos
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return opts


def _cpu_session():
    import onnxruntime as ort
    return ort.InferenceSession(MODEL, sess_options=_options(), providers=["CPUExecutionProvider"])


def _gpu_session():
    """The Mac's graphics chip, about 10 times faster (M2 Pro). None if it isn't there or its results aren't right."""
    if sys.platform != "darwin":
        return None
    try:
        import onnxruntime as ort
        cache = os.path.expanduser("~/Library/Caches/SpektraGalleryAI/coreml")
        os.makedirs(cache, exist_ok=True)
        with _one_at_a_time():      # several processes may start together: only one prepares the cache
            gpu = ort.InferenceSession(MODEL, sess_options=_options(), providers=[
                ("CoreMLExecutionProvider", {"ModelFormat": "MLProgram", "MLComputeUnits": "CPUAndGPU",
                                             "RequireStaticInputShapes": "1", "ModelCacheDirectory": cache}),
                "CPUExecutionProvider"])
            x = np.random.default_rng(0).random((1, 3, TILE, TILE), np.float32) * 0.3
            a, b = gpu.run(None, {"input": x})[0], _cpu_session().run(None, {"input": x})[0]
        if np.isfinite(a).all() and float(np.abs(a - b).max()) < 0.01:
            return gpu
        print("AI denoise: the graphics chip gave a different result, using the processor", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"AI denoise: using the processor ({type(e).__name__}: {e})", flush=True)
    return None


def _run(tile: np.ndarray) -> np.ndarray:
    global _session
    sess = _get_session()
    x = {"input": np.ascontiguousarray(tile.transpose(2, 0, 1)[None], np.float32)}
    with _one_at_a_time():
        try:
            res = sess.run(None, x)[0]
            if not np.isfinite(res).all():
                raise ValueError("invalid values")
        except Exception:  # noqa: BLE001
            if sess.get_providers()[0] == "CPUExecutionProvider":
                raise
            _session = _cpu_session()       # the graphics chip failed (e.g. out of memory): carry on without it
            res = _session.run(None, x)[0]
    return res[0].transpose(1, 2, 0)


@contextlib.contextmanager
def _one_at_a_time():
    """One tile at a time on the whole computer: the network already uses the whole graphics chip (or every
    core), and exports run in several processes."""
    import fcntl
    with open(os.path.join(tempfile.gettempdir(), f"spektra-denoise-{os.getuid()}.lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _matrices():
    global _to_prophoto
    if _to_prophoto is None:
        import engine
        _to_prophoto = engine._matrix_to_prophoto("ITU-R BT.2020")
    return np.linalg.inv(_to_prophoto).astype(np.float32), _to_prophoto


def _brightness(lin: np.ndarray) -> float:
    return max(float(np.minimum(lin[::4, ::4], 4.0).mean()), 1e-6)


def ai_denoise(lin: np.ndarray, known: tuple[np.ndarray, np.ndarray] | None = None) -> np.ndarray:
    """The network's own result, at full strength (``apply`` finishes it). ``known``: an earlier (input, result) of
    this photo; the parts whose input is the same (everything away from a new AI Remove stroke) are reused."""
    H, W = lin.shape[:2]
    to2020, back = _matrices()
    scale = LEVEL / _brightness(lin if known is None else known[0])
    ny, nx = -(-H // CORE), -(-W // CORE)
    out = np.zeros((H, W, 3), np.float32) if known is None else np.array(known[1], np.float32)
    ramp = np.concatenate([np.arange(1, 2 * FADE + 1), np.full(CORE - 2 * FADE, 2 * FADE + 1),
                           np.arange(2 * FADE, 0, -1)]).astype(np.float32) / (2 * FADE + 1)
    for y, x in ((y, x) for y in range(ny) for x in range(nx)):
        if known is not None:
            a = (slice(max(0, y * CORE - PAD), (y + 1) * CORE + PAD), slice(max(0, x * CORE - PAD), (x + 1) * CORE + PAD))
            if np.array_equal(lin[a], known[0][a]):
                continue
        iy = np.arange(y * CORE - PAD, y * CORE - PAD + TILE)
        ix = np.arange(x * CORE - PAD, x * CORE - PAD + TILE)
        tile = (lin[_mirror(iy, H)[:, None], _mirror(ix, W)[None, :]] * scale) @ to2020
        res = (_run(tile) @ back) / scale
        # neighbouring tiles fade into each other over 2 * FADE pixels, so no borders show
        m = PAD - FADE
        iy, ix = iy[m:TILE - m], ix[m:TILE - m]
        wy, wx = ramp.copy(), ramp.copy()
        if y == 0: wy[:2 * FADE] = 1
        if x == 0: wx[:2 * FADE] = 1
        if y == ny - 1: wy[-2 * FADE:] = 1
        if x == nx - 1: wx[-2 * FADE:] = 1
        oy, ox = (iy >= 0) & (iy < H), (ix >= 0) & (ix < W)
        res, k = res[m:TILE - m, m:TILE - m][oy][:, ox], (wy[oy][:, None] * wx[ox][None, :])[..., None]
        at = (slice(iy[oy][0], iy[oy][-1] + 1), slice(ix[ox][0], ix[ox][-1] + 1))
        if known is None:
            out[at] += res * k
        else:
            out[at] += (res - out[at]) * k
    return np.maximum(out, 0.0, out=out)


def _mirror(i: np.ndarray, n: int) -> np.ndarray:
    if n == 1:
        return np.zeros_like(i)
    i = np.abs(i) % (2 * n - 2)
    return np.where(i >= n, 2 * n - 2 - i, i)


def _keep_brightness(src: np.ndarray, res: np.ndarray) -> np.ndarray:
    """Give the result the photo's own brightness and color over broad areas (in place): noise reduction only
    decides the detail."""
    from scipy.ndimage import gaussian_filter
    H, W = src.shape[:2]
    f = min(8, H, W)
    h, w = -(-H // f), -(-W // f)
    lo = np.empty((h, w, 3), np.float32)
    for y in range(h):
        d = src[y * f:(y + 1) * f] - res[y * f:(y + 1) * f]
        lo[y] = np.add.reduceat(d.mean(0), np.arange(0, W, f), axis=0) / np.minimum(f, W - np.arange(0, W, f))[:, None]
    _add_coarse(res, gaussian_filter(lo, (3, 3, 0), mode="nearest"), f)
    return res


@njit(parallel=True, fastmath=True, cache=True)
def _add_coarse(res, lo, f):
    H, W, _ = res.shape
    h, w, _ = lo.shape
    for y in prange(H):
        v = min(max((y + 0.5) / f - 0.5, 0.0), h - 1.0)
        y0 = min(int(v), max(h - 2, 0)); y1 = min(y0 + 1, h - 1); fy = v - y0
        for x in range(W):
            u = min(max((x + 0.5) / f - 0.5, 0.0), w - 1.0)
            x0 = min(int(u), max(w - 2, 0)); x1 = min(x0 + 1, w - 1); fx = u - x0
            for c in range(3):
                a = lo[y0, x0, c] * (1 - fx) + lo[y0, x1, c] * fx
                b = lo[y1, x0, c] * (1 - fx) + lo[y1, x1, c] * fx
                res[y, x, c] = max(res[y, x, c] + a * (1 - fy) + b * fy, 0.0)


# --------------------------------------------------------------------------
# manual: undecimated wavelets on brightness and two color differences

LUMA_LEVELS, COLOR_LEVELS = 5, 6
M_TILE, M_PAD = 1024, 2 * (2 ** COLOR_LEVELS - 1)
BINS = 12
# how much of white noise falls in each level of this wavelet
_WHITE = np.array([0.889, 0.200, 0.0857, 0.0413, 0.0205, 0.0103], np.float32)


@njit(parallel=True, fastmath=True, cache=True)
def _to_ycc(rgb, scale):
    """Square root (evens out photon noise), then brightness and two color differences."""
    h, w, _ = rgb.shape
    out = np.empty((3, h, w), np.float32)
    for y in prange(h):
        for x in range(w):
            r = np.sqrt(max(rgb[y, x, 0] * scale, 0.0) + 1e-4)
            g = np.sqrt(max(rgb[y, x, 1] * scale, 0.0) + 1e-4)
            b = np.sqrt(max(rgb[y, x, 2] * scale, 0.0) + 1e-4)
            out[0, y, x] = 0.25 * r + 0.5 * g + 0.25 * b
            out[1, y, x] = r - g
            out[2, y, x] = b - g
    return out


@njit(parallel=True, fastmath=True, cache=True)
def _from_ycc(ycc, scale):
    _, h, w = ycc.shape
    out = np.empty((h, w, 3), np.float32)
    for y in prange(h):
        for x in range(w):
            u, v = ycc[1, y, x], ycc[2, y, x]
            g = ycc[0, y, x] - 0.25 * (u + v)
            for c, q in ((0, g + u), (1, g), (2, g + v)):
                q = max(q, 0.0)
                out[y, x, c] = max(q * q - 1e-4, 0.0) / scale
    return out


@njit(parallel=True, fastmath=True, cache=True)
def _smooth(a, step):
    """B3 spline blur with holes, the wavelet's low-pass."""
    h, w = a.shape
    tmp = np.empty((h, w), np.float32)
    out = np.empty((h, w), np.float32)
    for y in prange(h):
        y0, y1 = min(abs(y - 2 * step), h - 1), min(abs(y - step), h - 1)
        y3 = y + step if y + step < h else max(2 * h - 2 - y - step, 0)
        y4 = y + 2 * step if y + 2 * step < h else max(2 * h - 2 - y - 2 * step, 0)
        for x in range(w):
            tmp[y, x] = 0.0625 * (a[y0, x] + a[y4, x]) + 0.25 * (a[y1, x] + a[y3, x]) + 0.375 * a[y, x]
    for y in prange(h):
        for x in range(w):
            x0, x1 = min(abs(x - 2 * step), w - 1), min(abs(x - step), w - 1)
            x3 = x + step if x + step < w else max(2 * w - 2 - x - step, 0)
            x4 = x + 2 * step if x + 2 * step < w else max(2 * w - 2 - x - 2 * step, 0)
            out[y, x] = 0.0625 * (tmp[y, x0] + tmp[y, x4]) + 0.25 * (tmp[y, x1] + tmp[y, x3]) + 0.375 * tmp[y, x]
    return out


@njit(parallel=True, fastmath=True, cache=True)
def _shrink(d, guide, sigma, k, step):
    """Fade wavelet detail that is no stronger than the noise around it; keep edges and texture that are."""
    h, w = d.shape
    out = np.empty((h, w), np.float32)
    n = sigma.shape[0]
    for y in prange(h):
        for x in range(w):
            e = 0.0
            for dy in (-step, 0, step):
                yy = min(max(y + dy, 0), h - 1)
                for dx in (-step, 0, step):
                    q = d[yy, min(max(x + dx, 0), w - 1)]
                    e += q * q
            f = min(max(guide[y, x], 0.0), 0.9999) * (n - 1)
            i = int(f)
            t = k * (sigma[i] + (sigma[i + 1] - sigma[i]) * (f - i))
            out[y, x] = d[y, x] * max(0.0, 1.0 - t * t / (e / 9.0 + 1e-12))
    return out


def _noise(planes: np.ndarray, levels: int, which: int, guide: np.ndarray) -> np.ndarray:
    """Noise strength per wavelet level and brightness (levels x BINS), measured on flat detail in the photo."""
    out = np.zeros((levels, BINS), np.float32)
    a = planes[which]
    pos = np.clip(guide, 0, 0.9999) * (BINS - 1)
    idx = (pos + 0.5).astype(np.int32)
    fine = None
    for j in range(levels):
        b = _smooth(a, 1 << j)
        d = np.abs(a - b)
        a = b
        # the lower quartile, because real detail only ever adds to it (0.3186 sigma for pure noise)
        s = np.array([np.quantile(d[idx == i], 0.25) / 0.3186 if (idx == i).sum() > 400 else np.nan
                      for i in range(BINS)])
        ok = np.isfinite(s)
        s = np.interp(np.arange(BINS), np.nonzero(ok)[0], s[ok]) if ok.any() else np.zeros(BINS)
        if fine is None:
            fine = s / _WHITE[0]
        # demosaicing and resizing smear noise into coarser levels, but only so far; beyond that it is detail
        out[j] = np.minimum(s, 5.0 * fine * _WHITE[j]) if j else s
    return out


def manual(lin: np.ndarray, luma: float, detail: float, color: float) -> np.ndarray:
    H, W = lin.shape[:2]
    scale = 0.18 / _brightness(lin)
    # measure the noise on up to 9 patches spread over the photo
    n = min(320, H, W)
    ys = sorted({int(v) for v in np.linspace(0, H - n, 3)})
    xs = sorted({int(v) for v in np.linspace(0, W - n, 3)})
    patches = [_to_ycc(np.ascontiguousarray(lin[y:y + n, x:x + n], np.float32), scale) for y in ys for x in xs]
    guides = [_guide(p[0]) for p in patches]
    ls = np.median([_noise(p, LUMA_LEVELS, 0, g) for p, g in zip(patches, guides)], 0) if luma > 0 else None
    cs = [np.median([_noise(p, COLOR_LEVELS, c, g) for p, g in zip(patches, guides)], 0)
          for c in (1, 2)] if color > 0 else None
    del patches, guides
    kl = 1.7 * (luma / 100.0) ** 1.2         # 1.0 is already the full strength of the noise
    kc = 5.0 * (color / 100.0) ** 0.7
    # coarse levels hold little noise and much texture; more detail protects them all further
    ease = [(1.25 - 0.5 * detail / 100) * e for e in (1.0, 1.0, 0.9, 0.7, 0.5)]
    out = np.empty((H, W, 3), np.float32)
    for y in range(0, H, M_TILE):
        for x in range(0, W, M_TILE):
            Y0, X0 = max(0, y - M_PAD), max(0, x - M_PAD)
            Y1, X1 = min(H, y + M_TILE + M_PAD), min(W, x + M_TILE + M_PAD)
            t = _to_ycc(np.ascontiguousarray(lin[Y0:Y1, X0:X1], np.float32), scale)
            guide = _guide(t[0])
            if ls is not None:
                t[0] = _wavelet(t[0], guide, ls, [kl * e for e in ease])
            if cs is not None:
                for c in (1, 2):
                    t[c] = _wavelet(t[c], guide, cs[c - 1], [kc] * COLOR_LEVELS)
            y1, x1 = min(y + M_TILE, H), min(x + M_TILE, W)
            out[y:y1, x:x1] = _from_ycc(t, scale)[y - Y0:y1 - Y0, x - X0:x1 - X0]
    return out


def _guide(y: np.ndarray) -> np.ndarray:
    return _smooth(_smooth(y, 1), 2)


def _wavelet(a: np.ndarray, guide: np.ndarray, sigma: np.ndarray, k: list[float]) -> np.ndarray:
    out = np.zeros_like(a)
    for j in range(len(sigma)):
        b = _smooth(a, 1 << j)
        out += _shrink(a - b, guide, sigma[j].astype(np.float32), np.float32(k[j]), 1 << min(j, 2))
        a = b
    return out + a
