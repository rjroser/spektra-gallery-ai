"""Face, eye and focus checks for the Cull screen.

Small models that run on the CPU with onnxruntime (already part of the app):
  YuNet finds faces, MediaPipe's face mesh finds 478 points on each one, and MediaPipe's blendshape model turns those
  points into how closed each eye is. Focus is measured directly from the pixels (see ``blur_sigma``).
Runs in the Cull worker processes, so this file imports nothing heavy at the top.
"""
from __future__ import annotations

import math
import os
from functools import lru_cache

import numpy as np

MODELS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "face_models")
DETECT_LONG = 1280      # faces are looked for at this size: finds faces down to about 1% of the frame's long edge
MAX_FACES = 24
MIN_EYE = 10            # eye width, in units of its blur, below which "open or closed" would be a guess

# eye outline points: outer corner, two on the upper lid, inner corner, two on the lower lid
EYES = {"right": (33, 160, 158, 133, 153, 144), "left": (263, 387, 385, 362, 380, 373)}
BLINK = {"left": 9, "right": 10}    # positions in the blendshape output
# the 146 of 478 mesh points the blendshape model takes (mediapipe/tasks/cc/vision/face_landmarker)
BLEND_POINTS = [
    0, 1, 4, 5, 6, 7, 8, 10, 13, 14, 17, 21, 33, 37, 39, 40, 46, 52, 53, 54, 55, 58, 61, 63, 65, 66, 67, 70, 78, 80,
    81, 82, 84, 87, 88, 91, 93, 95, 103, 105, 107, 109, 127, 132, 133, 136, 144, 145, 146, 148, 149, 150, 152, 153,
    154, 155, 157, 158, 159, 160, 161, 162, 163, 168, 172, 173, 176, 178, 181, 185, 191, 195, 197, 234, 246, 249, 251,
    263, 267, 269, 270, 276, 282, 283, 284, 285, 288, 291, 293, 295, 296, 297, 300, 308, 310, 311, 312, 314, 317, 318,
    321, 323, 324, 332, 334, 336, 338, 356, 361, 362, 365, 373, 374, 375, 377, 378, 379, 380, 381, 382, 384, 385, 386,
    387, 388, 389, 390, 397, 398, 400, 402, 405, 409, 415, 454, 466, 468, 469, 470, 471, 472, 473, 474, 475, 476, 477]


@lru_cache(maxsize=3)
def _model(name: str):
    import onnxruntime as ort
    o = ort.SessionOptions()
    o.log_severity_level = 3
    o.intra_op_num_threads = 1      # several photos are checked at once, one per process
    o.inter_op_num_threads = 1
    return ort.InferenceSession(os.path.join(MODELS, name + ".onnx"), sess_options=o,
                                providers=["CPUExecutionProvider"])


# --------------------------------------------------------------------------
# faces

def detect(im, min_score: float = 0.7) -> list[dict]:
    """Faces in a PIL RGB image: box (x, y, w, h) and the two eye centres, in pixels, biggest first."""
    from PIL import Image
    sc = min(1.0, DETECT_LONG / max(im.size))
    w, h = max(1, round(im.width * sc)), max(1, round(im.height * sc))
    small = np.asarray(im.resize((w, h), Image.BILINEAR) if sc < 1 else im, np.float32)
    W, H = -(-w // 32) * 32, -(-h // 32) * 32
    x = np.zeros((1, 3, H, W), np.float32)
    x[0, :, :h, :w] = small[..., ::-1].transpose(2, 0, 1)       # the model takes BGR
    out = _model("face_detect").run(None, {"input": x})
    boxes, points, scores = [], [], []
    for i, stride in enumerate((8, 16, 32)):
        cls, obj, box, kps = (out[i + 3 * j][0] for j in range(4))
        sco = np.sqrt(np.clip(cls[:, 0], 0, 1) * np.clip(obj[:, 0], 0, 1))
        keep = np.nonzero(sco >= min_score)[0]
        cols = W // stride
        gx, gy = (keep % cols).astype(np.float32), (keep // cols).astype(np.float32)
        b, k = box[keep], kps[keep].reshape(-1, 5, 2)
        cx, cy = (gx + b[:, 0]) * stride, (gy + b[:, 1]) * stride
        bw, bh = np.exp(b[:, 2]) * stride, np.exp(b[:, 3]) * stride
        boxes.append(np.stack([cx - bw / 2, cy - bh / 2, bw, bh], 1))
        points.append((k + np.stack([gx, gy], 1)[:, None]) * stride)
        scores.append(sco[keep])
    box, pts, sco = np.concatenate(boxes), np.concatenate(points), np.concatenate(scores)
    found = []
    for i in np.argsort(-sco):
        if all(_overlap(box[i], box[j]) < 0.3 for j in found):
            found.append(i)
    found.sort(key=lambda i: -box[i][2] * box[i][3])
    return [{"box": (box[i] / sc).tolist(), "eyes": (pts[i][:2] / sc).tolist(), "score": float(sco[i])}
            for i in found[:MAX_FACES]]


def _overlap(a, b) -> float:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    i = max(0.0, w) * max(0.0, h)
    return i / (a[2] * a[3] + b[2] * b[3] - i + 1e-9)


def _mesh(im, face: dict) -> tuple[np.ndarray, float]:
    """478 (x, y) points in image pixels, and how sure the model is that this is a face."""
    from PIL import Image
    x, y, w, h = face["box"]
    (rx, ry), (lx, ly) = face["eyes"]
    a = math.atan2(ly - ry, lx - rx)        # turn the face upright
    side = 1.5 * max(w, h)
    cx, cy, k = x + w / 2, y + h / 2, side / 256
    c, s = math.cos(a) * k, math.sin(a) * k
    # output pixel (u, v) -> image pixel
    m = (c, -s, cx - 128 * c + 128 * s, s, c, cy - 128 * s - 128 * c)
    r = int(side * 0.75) + 2                # shrink big faces first, or sampling every k-th pixel is noisy
    x0, y0 = int(cx) - r, int(cy) - r
    crop = im.crop((x0, y0, x0 + 2 * r, y0 + 2 * r))
    f = max(1, int(k))
    if f > 1:
        crop = crop.reduce(f)
    m2 = (m[0] / f, m[1] / f, (m[2] - x0) / f, m[3] / f, m[4] / f, (m[5] - y0) / f)
    t = crop.transform((256, 256), Image.AFFINE, m2, Image.BILINEAR)
    pts, sure, _ = _model("face_mesh").run(None, {"input_12": np.asarray(t, np.float32)[None] / 255.0})
    p = pts.reshape(478, 3)[:, :2]
    return np.stack([m[0] * p[:, 0] + m[1] * p[:, 1] + m[2], m[3] * p[:, 0] + m[4] * p[:, 1] + m[5]], 1), float(sure.ravel()[0])


SKIN = {"right": ((230, 229, 231), (50, 205)), "left": ((450, 449, 451), (280, 425))}   # just under the eye, and the cheek


def lens_signs(im, pts: np.ndarray, side: str) -> tuple[float, float]:
    """How unlike the cheek the skin just under an eye is: (brightness in stops, colour). Large behind sunglasses."""
    r = max(2.0, 0.09 * float(np.hypot(*(pts[EYES[side][0]] - pts[EYES[side][3]]))))
    vals = []
    for spots in SKIN[side]:
        px = [np.asarray(im.crop((int(x - r), int(y - r), int(x + r) + 1, int(y + r) + 1)), np.float32).reshape(-1, 3)
              for x, y in pts[list(spots)]]
        vals.append((np.median(np.concatenate(px), 0) / 255 + 0.004) ** 2.2)
    under, cheek = vals
    cu, cc = under / under.sum(), cheek / cheek.sum()
    return float(np.log2(under.mean() / cheek.mean())), float(np.abs(cu - cc).sum())


def sunglasses(im, pts: np.ndarray) -> bool:
    """Dark or mirrored lenses over the eyes: whatever the models say about the eyes behind them is a guess."""
    (b1, c1), (b2, c2) = (lens_signs(im, pts, s) for s in EYES)
    return (b1 + b2) / 2 < -3.5 or (c1 + c2) / 2 > 0.28     # deep-set or shaded eyes reach about -2.5 stops


def _openness(p: np.ndarray) -> float:
    """Height of the eye opening relative to its width."""
    d = lambda i, j: float(np.hypot(*(p[i] - p[j])))    # noqa: E731
    return (d(1, 5) + d(2, 4)) / (2 * d(0, 3) + 1e-6)


def check_face(im, face: dict) -> dict:
    """Eyes and focus of one face. ``eyes`` is open / partly / closed, or None when it can't be told."""
    pts, sure = _mesh(im, face)
    x, y, w, h = face["box"]
    out = {"box": [x, y, w, h], "eyes": None, "closed": None, "focus": None,
           "face_blur": blur_sigma(_gray(im, (x, y, x + w, y + h)))}
    if sure < 0.5:
        return out
    blend = _model("face_blend").run(None, {"serving_default_input_points:0": pts[None, BLEND_POINTS].astype(np.float32)})[0]
    # a turned head hides one eye: trust only the eyes that are seen well enough
    widths = {s: float(np.hypot(*(pts[EYES[s][0]] - pts[EYES[s][3]]))) for s in EYES}
    widest = max(widths.values())
    seen = [s for s in EYES if widths[s] > 0.55 * widest]
    out["eye_at"] = [pts[list(EYES[s])].mean(0).tolist() for s in seen]
    out["focus"], out["eye_width"] = eye_focus(im, pts, seen), widest
    # blurred open eyes look closed to the model. Judged on the whole face: closed eyes have few edges of their own
    blur = out["face_blur"]
    if widest < MIN_EYE * max(1.0, blur or 1.0) or sunglasses(im, pts):
        return out
    shut = [eye_closed(float(blend[BLINK[s]]), _openness(pts[list(EYES[s])])) for s in seen]
    out["closed"] = round(max(shut), 3)     # one shut eye is enough to spoil a photo
    out["eyes"] = "closed" if out["closed"] >= 0.6 else "partly" if out["closed"] >= 0.42 else "open"
    return out


def eye_closed(blink: float, openness: float) -> float:
    """0 (open) to 1 (closed), from the blendshape score and the measured opening."""
    measured = float(np.clip((0.30 - openness) / 0.22, 0, 1))
    return 0.6 * float(np.clip(blink, 0, 1)) + 0.4 * measured


# --------------------------------------------------------------------------
# focus

def blur_sigma(gray: np.ndarray, floor: float = 6.0) -> float | None:
    """How blurred the edges in a patch are, as the sigma (in pixels) of an equivalent Gaussian blur.

    A step edge blurred by b has a peak gradient proportional to 1/sqrt(b^2 + s^2) after smoothing by s. Comparing
    two smoothings gives b, whatever the edge's contrast, so a soft-lit face and a harsh one compare fairly.
    Measured across and along, and the worse direction counts, so motion blur isn't hidden by the edges it spares.
    None if the patch has no edges stronger than ``floor`` (0-255 levels).
    """
    from scipy.ndimage import gaussian_filter
    if min(gray.shape) < 12:
        return None
    s1, s2 = 1.0, 2.5
    a, b = gaussian_filter(gray, s1), gaussian_filter(gray, s2)
    res = []
    for ax in (0, 1):
        ga, gb = np.abs(np.gradient(a, axis=ax)), np.abs(np.gradient(b, axis=ax))
        ga, gb = ga[3:-3, 3:-3].ravel(), gb[3:-3, 3:-3].ravel()
        lim = np.percentile(gb, 96)
        if lim * s2 * 2.5 < floor:
            continue
        top = gb >= lim
        r = float(np.mean(ga[top]) / np.mean(gb[top]))
        r = min(max(r, 1.0005), s2 / s1 - 0.001)
        res.append(math.sqrt(max(0.0, (s2 * s2 - r * r * s1 * s1) / (r * r - 1))))
    return max(res) if res else None


def focus_word(sigma: float | None) -> str | None:
    """Sharp / soft / blurry, for a blur measured in pixels of a photo about 4000 px long."""
    return None if sigma is None else "sharp" if sigma < 2.6 else "soft" if sigma < 3.8 else "blurry"


def face_focus_word(sigma: float | None, eye_width: float) -> str | None:
    """The same for a face, where the blur matters in proportion to the eye: a close-up can take more of it.

    Both in pixels of a 4096 px photo. The limits come from judging real photos by eye.
    """
    if sigma is None:
        return None
    part = sigma / max(eye_width, 1.0)
    if sigma >= 3.8 and part > 0.04:
        return "blurry"
    return "soft" if sigma >= 1.2 and part > 0.095 or sigma >= 2.6 and part > 0.02 else "sharp"


def _gray(im, box) -> np.ndarray:
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(im.width, x1), min(im.height, y1)
    if x1 - x0 < 12 or y1 - y0 < 12:
        return np.zeros((0, 0), np.float32)
    return np.asarray(im.crop((x0, y0, x1, y1)).convert("L"), np.float32)


def eye_focus(im, pts: np.ndarray, seen: list[str]) -> float | None:
    """Blur at the sharper eye (with a wide aperture only the near eye is meant to be in focus)."""
    vals = []
    for s in seen:
        p = pts[list(EYES[s])]
        c, w = p.mean(0), float(np.hypot(*(p[0] - p[3])))
        r = max(10.0, 0.85 * w)
        v = blur_sigma(_gray(im, (c[0] - r, c[1] - r * 0.8, c[0] + r, c[1] + r * 0.6)))
        if v is not None:
            vals.append(v)
    return round(min(vals), 2) if vals else None


def scene_focus(im) -> float | None:
    """Blur of the sharpest part of a photo without faces: something in the frame should be in focus."""
    t = max(48, max(im.size) // 12)
    f = 4 if t >= 160 else 1
    small = np.asarray((im.reduce(f) if f > 1 else im).convert("L"), np.float32)
    detail = np.abs(np.diff(small, axis=0, prepend=small[:1])) + np.abs(np.diff(small, axis=1, prepend=small[:, :1]))
    k = t // f
    tiles = [(float((detail[y:y + k, x:x + k] ** 2).mean()), x * f, y * f)
             for y in range(0, small.shape[0] - k // 2, k) for x in range(0, small.shape[1] - k // 2, k)]
    # only the most detailed tiles can be the sharpest, and measuring them all would take seconds
    vals = [v for _, x, y in sorted(tiles, reverse=True)[:16]
            if (v := blur_sigma(_gray(im, (x, y, x + t, y + t)), floor=14.0)) is not None]
    return round(float(np.percentile(vals, 15)), 2) if vals else None


def check(im) -> dict:
    """Everything the Cull screen shows about a photo (positions are fractions of the width and height)."""
    faces = [check_face(im, f) for f in detect(im)]
    faces = [f for f in faces if f["box"][2] >= 0.012 * max(im.size)]
    W, H = im.size
    k = max(1.0, max(im.size) / 4096)       # blur is judged at the size of a 4096 px photo, whatever the camera
    for f in faces:
        f["focus"] = f["focus"] and round(f["focus"] / k, 2)
        f["word"] = face_focus_word(f["focus"], f.get("eye_width", 0) / k)
    # people in the background: much smaller than the main face, so they don't count against the photo
    big = max((f["box"][2] * f["box"][3] for f in faces), default=0)
    out = []
    for f in faces:
        x, y, w, h = f["box"]
        out.append({"box": [round(x / W, 4), round(y / H, 4), round(w / W, 4), round(h / H, 4)],
                    "eyes": f["eyes"], "closed": f["closed"], "blur": f["focus"], "focus": f["word"],
                    "main": w * h >= 0.12 * big,
                    "at": [[round(px / W, 4), round(py / H, 4)] for px, py in f.get("eye_at", [])]})
    main = [f for f in out if f["main"]]
    known = [f for f in main if f["blur"] is not None]
    if known:
        best = min(known, key=lambda f: f["blur"])
        blur, focus = best["blur"], best["focus"]
    elif main:      # eyes not found, as in a side view: a sharp background mustn't make up for a blurred face
        vals = [f["face_blur"] / k for f in faces if f["face_blur"] and f["box"][2] * f["box"][3] >= 0.12 * big]
        blur = round(min(vals), 2) if vals else None
        focus = "soft" if blur and blur > 3.25 else None
    else:
        scene = scene_focus(im)
        blur = scene and round(scene / k, 2)
        focus = focus_word(blur)
    states = [f["eyes"] for f in main]
    return {"faces": out, "blur": blur, "focus": focus,
            "eyes": next((s for s in ("closed", "partly", "open") if s in states), None)}
