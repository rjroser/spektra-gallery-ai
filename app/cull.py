"""Cull screen: look through a memory card or folder at once, check eyes and focus, and import only the keepers.

Nothing is imported or developed here. Every photo already carries a ready-made JPEG (cameras put one inside each RAW
file), so that is what is shown, a few hundredths of a second per photo. The photos on screen are always done first.

  ``extract`` / ``analyze`` / ``full``   run in worker processes, one photo at a time
  ``CullSession``                        one open card or folder: photos, marks, groups, and the work queue
  ``ImportJob``                          copies the chosen photos off a card

Marks are kept in Application Support/SpektraGalleryAI/culls, so closing the app loses nothing. The files on the card
are only ever read.
"""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import io
import json
import os
import shutil
import sys
import threading
import time

import numpy as np

THUMB = 420
VIEW = 2048
CHECK = 4096        # eyes and focus are checked at about this size or more
UNREADABLE = "Can't be read. The file may be damaged, or its camera too new for this Mac."
SKIP_DIRS = {"foxden exports", "spektra exports", "$recycle.bin", "system volume information"}
SKIP_SUFFIX = (".app", ".photoslibrary", ".lrdata", ".lrcat-data", ".cocatalog", ".cosessiondb")


# --------------------------------------------------------------------------
# worker side

def _raw_exts():
    import engine_formats
    return engine_formats.RAW_EXT


def _is_raw(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in _raw_exts()


def _orientation(im) -> int:
    try:
        return int(im.getexif().get(274, 1) or 1)
    except Exception:  # noqa: BLE001
        return 1


def _turn(im, o: int):
    from PIL import Image
    T = Image.Transpose
    op = {2: T.FLIP_LEFT_RIGHT, 3: T.ROTATE_180, 4: T.FLIP_TOP_BOTTOM, 5: T.TRANSPOSE, 6: T.ROTATE_270,
          7: T.TRANSVERSE, 8: T.ROTATE_90}.get(o)
    return im.transpose(op) if op is not None else im


def _embedded(path: str):
    """The camera's own JPEG from inside a RAW file: (jpeg bytes, EXIF orientation), or (None, 1)."""
    import rawpy
    from PIL import Image
    try:
        with rawpy.imread(path) as raw:
            flip = {3: 3, 5: 8, 6: 6}.get(int(raw.sizes.flip), 1)
            th = raw.extract_thumb()
            if th.format == rawpy.ThumbFormat.JPEG:
                data = bytes(th.data)
                own = _orientation(Image.open(io.BytesIO(data)))
                return data, own if own != 1 else flip
            buf = io.BytesIO()
            Image.fromarray(th.data).save(buf, "JPEG", quality=92)
            return buf.getvalue(), flip
    except Exception:  # noqa: BLE001  (a format LibRaw can't open: try the metadata library)
        pass
    try:
        import exiv2
        img = exiv2.ImageFactory.open(path)
        img.readMetadata()
        pm = exiv2.PreviewManager(img)
        props = list(pm.getPreviewProperties())
        if props:
            data = bytes(pm.getPreviewImage(max(props, key=lambda p: p.width_ * p.height_)).data())
            o = 1
            for d in img.exifData():
                if d.key() == "Exif.Image.Orientation":
                    o = int(d.toInt64())
            return data, o
    except Exception:  # noqa: BLE001
        pass
    return None, 1


def _imageio(path: str, long_edge: int):
    """macOS's own reader, for files the others can't open."""
    import Quartz
    from Foundation import NSURL
    from PIL import Image
    src = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(path), None)
    if src is None:
        raise IOError("macOS can't open this file")
    cg = Quartz.CGImageSourceCreateThumbnailAtIndex(src, 0, {
        Quartz.kCGImageSourceCreateThumbnailFromImageAlways: True, Quartz.kCGImageSourceCreateThumbnailWithTransform: True,
        Quartz.kCGImageSourceThumbnailMaxPixelSize: long_edge})
    if cg is None:
        raise IOError("macOS can't read this file")
    w, h = Quartz.CGImageGetWidth(cg), Quartz.CGImageGetHeight(cg)
    buf = bytearray(w * h * 4)
    ctx = Quartz.CGBitmapContextCreate(buf, w, h, 8, w * 4, Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
                                       Quartz.kCGImageAlphaNoneSkipLast)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, w, h), cg)
    return Image.frombuffer("RGBX", (w, h), bytes(buf), "raw", "RGBX", 0, 1).convert("RGB")


def _develop_half(path: str):
    """A plain half-size development, for cameras whose built-in JPEG is too small to judge focus."""
    import rawpy
    from PIL import Image
    with rawpy.imread(path) as raw:
        return Image.fromarray(raw.postprocess(half_size=True, use_camera_wb=True, no_auto_bright=False))


def _open_jpeg(data, o: int, long_edge: int | None):
    from PIL import Image
    im = Image.open(io.BytesIO(data) if isinstance(data, bytes) else data)
    icc = im.info.get("icc_profile")
    size = im.size
    if long_edge and im.format == "JPEG":
        k = long_edge / max(size)
        if k < 1:   # decode at 1/2, 1/4 or 1/8 size, never below what is needed
            im.draft("RGB", (max(1, int(size[0] * k)), max(1, int(size[1] * k))))
    im = im.convert("RGB")
    if o in (5, 6, 7, 8) and size[0] < size[1]:
        o = 1       # already stored upright
    return _turn(im, o), (size[1], size[0]) if o >= 5 else size, icc


def load(path: str, long_edge: int, jpg: str | None = None, *, detail: bool = False):
    """A photo as the camera shows it: (PIL image at least long_edge long if available, full size, ICC profile).

    ``jpg`` is the camera's separate JPEG of the same shot. ``detail`` insists on enough pixels to judge focus.
    """
    from PIL import Image
    need = 2600 if detail else 1000
    best = None
    if _is_raw(path):
        data, o = _embedded(path)
        if data:
            try:
                best = _open_jpeg(data, o, long_edge)
            except Exception:  # noqa: BLE001  (damaged preview)
                best = None
        if best and max(best[1]) >= need:
            return best
        if jpg:
            try:
                return load(jpg, long_edge)
            except Exception:  # noqa: BLE001
                pass
        try:
            im = _develop_half(path)
            if best is None or max(im.size) > max(best[1]):
                return im, im.size, None
        except Exception:  # noqa: BLE001
            pass
        if best:
            return best
        im = _imageio(path, long_edge)
        return im, im.size, None
    ext = os.path.splitext(path)[1].lower()
    if ext in (".heic", ".heif", ".hif"):
        import pillow_heif
        pillow_heif.register_heif_opener()      # applies the rotation itself
    if ext == ".exr" or ext in (".tif", ".tiff"):
        im = _tiff(path)
        return im, im.size, None
    with open(path, "rb") as f:
        im = Image.open(f)
        o = _orientation(im)
        if im.format == "JPEG":
            f.seek(0)
            return _open_jpeg(f, o, long_edge)
        icc, im = im.info.get("icc_profile"), im.convert("RGB")
    im = _turn(im, o) if ext == ".png" else im
    return im, im.size, icc


def _tiff(path: str):
    import OpenImageIO as oiio
    from PIL import Image
    buf = oiio.ImageBuf(path)
    if buf.has_error:
        raise IOError(buf.geterror())
    linear = buf.spec().format.basetype in (oiio.FLOAT, oiio.HALF, oiio.DOUBLE)
    buf = oiio.ImageBufAlgo.reorient(buf)
    px = np.asarray(buf.get_pixels(oiio.FLOAT))
    px = np.repeat(px[..., :1], 3, 2) if px.shape[2] < 3 else px[..., :3]
    if linear:
        px = np.clip(px, 0, None) ** (1 / 2.2)
    return Image.fromarray((np.clip(px, 0, 1) * 255 + 0.5).astype(np.uint8))


def shot_info(path: str) -> dict:
    """Capture time (with fractions of a second when the camera stores them) and exposure, from the metadata."""
    out: dict = {}
    try:
        import exiv2
        exiv2.LogMsg.setLevel(exiv2.LogMsg.Level.mute)      # it logs every oddity in camera metadata
        img = exiv2.ImageFactory.open(path)
        img.readMetadata()
        want = {"Exif.Photo.DateTimeOriginal": "date", "Exif.Image.DateTimeOriginal": "date2", "Exif.Image.DateTime": "date3",
                "Exif.Photo.SubSecTimeOriginal": "sub", "Exif.Photo.ExposureTime": "shutter", "Exif.Photo.FNumber": "f",
                "Exif.Photo.ISOSpeedRatings": "iso", "Exif.Photo.FocalLength": "mm", "Exif.Image.Model": "camera"}
        got = {}
        for d in img.exifData():
            k = want.get(d.key())
            if k and k not in got:
                got[k] = d.toString().strip() if k in ("date", "date2", "date3", "sub", "camera") else d.print().strip()
        date = got.get("date") or got.get("date2") or got.get("date3")
        if date:
            t = time.mktime(time.strptime(date[:19], "%Y:%m:%d %H:%M:%S"))
            sub = got.get("sub", "")
            out["t"] = t + (float("0." + sub) if sub.isdigit() else 0.0)
        out["camera"] = got.get("camera", "")
        out["exp"] = "  ".join(v for v in (got.get("mm", ""), got.get("f", "").replace("F", "ƒ/"), got.get("shutter", ""),
                                           "ISO " + got["iso"] if got.get("iso") else "") if v and v != "(0)")
    except Exception:  # noqa: BLE001  (no metadata)
        pass
    return out


def _fit(im, long_edge: int):
    from PIL import Image
    k = long_edge / max(im.size)
    if k >= 1:
        return im
    return im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.BICUBIC, reducing_gap=1.5)


def _save(im, path: str, icc, quality=86) -> None:
    tmp = path + ".tmp"
    im.save(tmp, "JPEG", quality=quality, **({"icc_profile": icc} if icc else {}))
    os.replace(tmp, path)


def extract(src: str, prefix: str, jpg: str | None) -> dict:
    """First pass: the thumbnail, the screen-size photo, and when it was taken."""
    im, size, icc = load(src, VIEW, jpg)
    view = im if max(im.size) < 1.45 * VIEW else _fit(im, VIEW)     # shrinking a little costs more than it saves
    _save(view, prefix + "_v.jpg", icc)
    _save(_fit(view, THUMB), prefix + "_t.jpg", icc, 82)
    sig = np.asarray(view.resize((12, 12), 5), np.uint8)       # 5: box filter
    info = shot_info(src)
    return {"w": size[0], "h": size[1], "sig": sig.tobytes().hex(), "t": info.get("t") or os.stat(src).st_mtime,
            "camera": info.get("camera", ""), "exp": info.get("exp", "")}


def analyze(src: str, prefix: str, jpg: str | None) -> dict:
    """Second pass: eyes and focus, and a close-up of each face."""
    import faces
    im, _, icc = load(src, CHECK, jpg, detail=True)
    if max(im.size) > 1.6 * CHECK:
        im = _fit(im, CHECK)
    r = faces.check(im)
    for i, f in enumerate(r["faces"]):
        x, y, w, h = f["box"]
        cx, cy, s = (x + w / 2) * im.width, (y + h / 2) * im.height, 0.68 * max(w * im.width, h * im.height)
        _save(_fit(im.crop((round(cx - s), round(cy - s), round(cx + s), round(cy + s))), 420), f"{prefix}_f{i}.jpg", icc, 88)
    return r


def full(src: str, prefix: str, jpg: str | None) -> dict:
    """The most detailed ready-made version, for zooming in."""
    out = prefix + "_x.jpg"
    if _is_raw(src):
        data, o = _embedded(src)
        if data:
            from PIL import Image
            head = Image.open(io.BytesIO(data))
            if max(head.size) >= 2600 and _orientation(head) == o:      # the browser turns it by itself
                with open(out + ".tmp", "wb") as f:
                    f.write(data)
                os.replace(out + ".tmp", out)
                return {}
    im, _, icc = load(src, 20000, jpg, detail=True)
    _save(im, out, icc, 92)
    return {}


# --------------------------------------------------------------------------
# server side

def _sha(s: str, n: int = 16) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:n]


def _write_json(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _read_json(path: str) -> dict:
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def find_photos(root: str, stop=lambda: False):
    """Yields (photo path relative to root, size, mtime, relative path of its camera JPEG or None), a folder at a time."""
    import engine_formats as ef
    # on a card, the camera's other top-level folders hold video and settings
    todo = ["DCIM"] if os.path.isdir(os.path.join(root, "DCIM")) else [""]
    system = os.path.expanduser("~/Library")
    while todo and not stop():
        rel = todo.pop(0)
        try:
            entries = sorted(os.scandir(os.path.join(root, rel)), key=lambda e: e.name.lower())
        except OSError:
            continue
        files: dict[str, list] = {}
        subs = []
        for e in entries:
            name = e.name
            if name.startswith("."):
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    if e.path != system and name.lower() not in SKIP_DIRS and not name.lower().endswith(SKIP_SUFFIX):
                        subs.append(os.path.join(rel, name))
                elif os.path.splitext(name)[1].lower() in ef.ALL_EXT and e.is_file():
                    st = e.stat()
                    files.setdefault(os.path.splitext(name)[0].lower(), []).append(
                        (os.path.join(rel, name), st.st_size, int(st.st_mtime)))
            except OSError:
                continue
        todo[:0] = subs
        for same in files.values():
            raws = [f for f in same if os.path.splitext(f[0])[1].lower() in ef.RAW_EXT]
            jpgs = [f for f in same if os.path.splitext(f[0])[1].lower() in (".jpg", ".jpeg")]
            for f in raws or same:
                yield (*f, jpgs[0][0] if raws and jpgs else None)


def similar(a: bytes, b: bytes) -> float:
    """-1 to 1: how alike two photos are, from their 12x12 miniatures (brightness pattern, less any colour change)."""
    x, y = (np.frombuffer(v, np.uint8).reshape(-1, 3).astype(np.float32) for v in (a, b))
    colour = float(np.abs((x - x.mean(1, keepdims=True)) - (y - y.mean(1, keepdims=True))).mean())
    p, q = x.mean(1) - x.mean(), y.mean(1) - y.mean()
    if p.std() < 4 and q.std() < 4:
        return 1.0 - colour / 40
    return float((p * q).sum() / (np.sqrt((p * p).sum() * (q * q).sum()) + 1e-6)) - colour / 60


def score(m: dict) -> float:
    """Higher is better. Used only to suggest the best photo of a group of similar ones."""
    main = [f for f in m.get("faces") or [] if f["main"]]
    s = 0.0
    if main:
        s -= sum({"closed": 3.0, "partly": 1.0}.get(f["eyes"], 0.0) + 0.3 * (f["closed"] or 0) for f in main) / len(main)
        s += 0.3 * min(len(main), 4)        # a face turned away isn't found
    if m.get("blur") is not None:
        s -= min(max(m["blur"] - 1.2, 0.0) * 0.8, 2.5)
    return s


META = ("w", "h", "sig", "t", "camera", "exp", "faces", "blur", "focus", "eyes")


class CullSession:
    def __init__(self, root: str, app_dir: str, cache_root: str, make_pool, n: int):
        self.root = root
        key = _sha("cull|" + root)
        self.id = key + format(int(time.time()) & 0xFFFFFF, "x")
        self.cache = os.path.join(cache_root, key)
        os.makedirs(self.cache, exist_ok=True)
        os.makedirs(os.path.join(app_dir, "culls"), exist_ok=True)
        self.marks_path = os.path.join(app_dir, "culls", key + ".json")
        self.meta_path = os.path.join(self.cache, "meta.json")
        self.marks: dict[str, dict] = _read_json(self.marks_path).get("marks", {})
        self.meta: dict[str, dict] = _read_json(self.meta_path)
        self.items: dict[str, dict] = {}
        self.order: list[str] = []
        self.cond = threading.Condition(threading.RLock())
        self.seq = 1
        self.changed: dict[str, int] = {}
        self.scanning, self.closed, self.gone = True, False, False
        self.todo = {"extract": [], "analyze": []}       # ids, in shooting order
        self.busy: set[tuple[str, str]] = set()
        self.want: list[str] = []
        self.full_wanted: list[str] = []
        self.regroup = self.dirty_marks = self.dirty_meta = False
        self.make_pool, self.n = make_pool, n
        self.pools: set = set()
        for f in (self._scan, self._housekeep, *([self._work] * n)):
            threading.Thread(target=f, daemon=True).start()

    # -- photos ------------------------------------------------------------
    def prefix(self, iid: str) -> str:
        return os.path.join(self.cache, iid)

    def _scan(self):
        batch, last = [], time.time()
        for rel, size, mtime, jpg in find_photos(self.root, lambda: self.closed):
            batch.append((rel, size, mtime, jpg))
            if len(batch) >= 200 or time.time() - last > 0.3:
                self._add(batch)
                batch, last = [], time.time()
        self._add(batch)
        with self.cond:
            self.scanning = False
            self.gone = not os.path.isdir(self.root)
            self._notify()

    def _add(self, batch):
        with self.cond:
            for rel, size, mtime, jpg in batch:
                key = f"{rel}|{size}|{mtime}"
                iid = _sha(key, 12)
                if iid in self.items:
                    continue
                mk = self.marks.get(key, {})
                m = self.meta.get(iid, {})
                it = {"id": iid, "key": key, "rel": rel, "name": os.path.basename(rel), "dir": os.path.dirname(rel),
                      "size": size, "jpg": jpg, "status": "pending", "checked": False, "g": iid, "best": False,
                      "t": float(mtime), "flag": mk.get("flag", 0), "rating": mk.get("rating", 0),
                      "imported": mk.get("imported", False)}
                have = m.get("sig") and os.path.exists(self.prefix(iid) + "_t.jpg") and os.path.exists(self.prefix(iid) + "_v.jpg")
                if have:
                    it.update({k: m[k] for k in META if k in m}, status="ok")
                    it["checked"] = "faces" in m
                    self.regroup = True
                self.items[iid] = it
                self.order.append(iid)
                self.todo["extract"].append(iid) if not have else None
                self.todo["analyze"].append(iid) if not it["checked"] else None
                self._touch(iid)
            self._notify()

    def _touch(self, iid):
        self.seq += 1
        self.changed[iid] = self.seq

    def _notify(self):
        self.seq += 1
        self.cond.notify_all()

    # -- work queue ----------------------------------------------------------
    def set_want(self, ids):
        with self.cond:
            self.want = [i for i in ids if i in self.items][:400]
            self.cond.notify_all()

    def _next(self):
        """The most useful thing to do now: zoom, then thumbnails (on screen first), then checks (same)."""
        for iid in self.full_wanted:
            if ("full", iid) not in self.busy and self.items[iid]["status"] == "ok":
                return "full", iid
        for kind in ("extract", "analyze"):
            left = self.todo[kind]
            if not left:
                continue
            for iid in self.want + left:
                it = self.items[iid]
                if (kind, iid) in self.busy or (kind == "extract") != (it["status"] == "pending") or \
                        it["status"] == "error" or (kind == "analyze" and it["checked"]):
                    continue
                return kind, iid
        return None

    def _work(self):
        """One worker process. A file that crashes a decoder takes only its own process down."""
        pool = None
        try:
            while not self.closed:
                with self.cond:
                    job = None if self.gone else self._next()
                    if job is None:
                        self.cond.wait(20 if pool else None)
                        if pool and not self.closed and (self.gone or self._next() is None):     # idle: give the memory back
                            self.pools.discard(pool)
                            pool.shutdown(wait=False)
                            pool = None
                        continue
                    self.busy.add(job)
                    kind, iid = job
                    it = self.items[iid]
                if pool is None:
                    pool = self.make_pool(1)
                    self.pools.add(pool)
                src = os.path.join(self.root, it["rel"])
                jpg = os.path.join(self.root, it["jpg"]) if it["jpg"] else None
                res, err = None, None
                try:
                    fn = {"extract": extract, "analyze": analyze, "full": full}[kind]
                    res = pool.submit(fn, src, self.prefix(iid), jpg).result(timeout=120)
                except (cf.BrokenExecutor, cf.TimeoutError, RuntimeError) as e:
                    err = UNREADABLE
                    print(f"Cull: {it['name']}: {kind}: {type(e).__name__} {e}", flush=True)
                    self.pools.discard(pool)
                    for p in list((getattr(pool, "_processes", None) or {}).values()):
                        p.terminate()
                    pool.shutdown(wait=False)
                    pool = None
                except Exception as e:  # noqa: BLE001
                    err = UNREADABLE
                    print(f"Cull: {it['name']}: {kind}: {type(e).__name__} {e}", flush=True)
                if self.closed:
                    return
                if err and not os.path.exists(src):
                    self.gone = not os.path.isdir(self.root) or self.gone
                self._finished(kind, iid, res, err)
        finally:
            if pool:
                pool.shutdown(wait=False)

    def _finished(self, kind, iid, res, err):
        with self.cond:
            self.busy.discard((kind, iid))
            it = self.items[iid]
            if kind == "full":
                self.full_wanted = [i for i in self.full_wanted if i != iid]
                it["full"] = "error" if err else "ok"
            elif self.gone and err:
                pass        # card pulled out: not the photo's fault, it is tried again next time
            else:
                self.todo[kind] = [i for i in self.todo[kind] if i != iid]
                if kind == "extract" and err:
                    it.update(status="error", error=err)
                    self.todo["analyze"] = [i for i in self.todo["analyze"] if i != iid]
                elif kind == "extract":
                    it.update(res, status="ok")
                else:
                    it["checked"] = True
                    it.update(res or {"faces": [], "blur": None, "focus": None, "eyes": None})
                if not err:
                    self.meta[iid] = {k: it[k] for k in META if k in it}
                    self.dirty_meta = True
                self.regroup = True
            self._touch(iid)
            self._notify()

    def wait_for(self, iid: str, kind: str, timeout: float = 25.0) -> bool:
        """Wait until a photo's files exist, doing it next."""
        end = time.time() + timeout
        path = self.prefix(iid) + "_x.jpg"
        with self.cond:
            it = self.items.get(iid)
            if it is None:
                return False
            if kind == "full":
                if os.path.exists(path):
                    return True
                it.pop("full", None)
                self.full_wanted = [iid] + [i for i in self.full_wanted if i != iid][:11]
                self.cond.notify_all()
            elif it["status"] == "pending":
                self.want = [iid] + self.want
                self.cond.notify_all()
            while not self.closed and not self.gone and time.time() < end:
                if (kind == "full" and (it.get("full") or iid not in self.full_wanted)) or (kind != "full" and it["status"] != "pending"):
                    break
                self.cond.wait(0.5)
        return os.path.exists(path) if kind == "full" else it["status"] == "ok"

    # -- groups of similar photos ----------------------------------------------
    def _housekeep(self):
        while not self.closed:
            time.sleep(0.6)
            try:
                if self.regroup:
                    self.group()
                self.save(meta=False)
                if self.dirty_meta and time.time() - getattr(self, "_meta_saved", 0) > 8:
                    self.save()
            except Exception:  # noqa: BLE001  (disk full, or similar: try again next time round)
                import traceback
                traceback.print_exc()

    def group(self):
        """Photos taken moments apart that look alike become one group, with a suggested best photo."""
        with self.cond:
            self.regroup = False
            ready = [i for i in self.items.values() if i["status"] == "ok"]
            ready.sort(key=lambda i: (i["camera"], i["t"], i["rel"]))
            groups, cur = [], []
            for it in ready:
                if cur:
                    p = cur[-1]
                    dt = it["t"] - p["t"]
                    alike = similar(bytes.fromhex(p["sig"]), bytes.fromhex(it["sig"])) if dt <= 20 else -1
                    same = p["camera"] == it["camera"] and alike > (0.35 if dt <= 1.5 else 0.7)
                    if not same:
                        groups.append(cur)
                        cur = []
                cur.append(it)
            if cur:
                groups.append(cur)
            for g in groups:
                # only once every photo of the group was checked, so the suggestion doesn't jump around
                best = max(g, key=score)["id"] if len(g) > 1 and all(i["checked"] for i in g) else None
                for it in g:
                    new = (g[0]["id"], it["id"] == best)
                    if (it["g"], it["best"]) != new:
                        it["g"], it["best"] = new
                        self._touch(it["id"])
            self.order.sort(key=lambda i: (self.items[i]["t"], self.items[i]["rel"].lower()))
            self._notify()

    # -- marks -------------------------------------------------------------------
    def mark(self, marks: dict):
        with self.cond:
            for iid, m in marks.items():
                it = self.items.get(iid)
                if not it:
                    continue
                if "flag" in m:
                    it["flag"] = max(-1, min(1, int(m["flag"])))
                if "rating" in m:
                    it["rating"] = max(0, min(5, int(m["rating"])))
                if m.get("imported"):
                    it["imported"] = True
                rec = {k: it[k] for k in ("flag", "rating", "imported") if it[k]}
                if rec:
                    self.marks[it["key"]] = rec
                else:
                    self.marks.pop(it["key"], None)
                self._touch(iid)
            self.dirty_marks = True
            self._notify()

    def save(self, meta: bool = True):
        with self.cond:
            marks = {"folder": self.root, "marks": dict(self.marks)} if self.dirty_marks else None
            info = dict(self.meta) if meta and self.dirty_meta else None
            self.dirty_marks = False
            if info is not None:
                self.dirty_meta, self._meta_saved = False, time.time()
        try:
            if marks is not None:
                _write_json(self.marks_path, marks)
        except OSError:
            self.dirty_marks = True
            raise
        if info is not None:
            _write_json(self.meta_path, info)

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()
        try:
            self.save()
        except OSError:
            pass
        self.kill()

    def kill(self):
        for pool in list(self.pools):
            for p in list((getattr(pool, "_processes", None) or {}).values()):
                try:
                    p.terminate()
                except Exception:  # noqa: BLE001
                    pass

    # -- for the page ----------------------------------------------------------------
    HIDE = ("key", "sig", "full", "size", "dir")

    def public(self, iid: str) -> dict:
        return {k: v for k, v in self.items[iid].items() if k not in self.HIDE}

    def poll(self, since: int, timeout: float = 20.0) -> dict:
        with self.cond:
            if self.seq <= since:
                self.cond.wait(timeout)
            ids = [i for i in self.order if self.changed.get(i, 0) > since]
            n = len(self.items)
            return {"id": self.id, "root": self.root, "seq": self.seq, "items": [self.public(i) for i in ids],
                    "progress": {"total": n, "scanning": self.scanning, "gone": self.gone,
                                 "shown": n - len(self.todo["extract"]), "checked": n - len(self.todo["analyze"])}}


# --------------------------------------------------------------------------
# importing

class ImportJob:
    """Copies photos to a folder. The originals stay where they are; nothing in the folder is ever overwritten."""

    def __init__(self, session: CullSession, ids: list[str], dest: str, with_jpeg: bool, on_done):
        self.s, self.dest, self.on_done = session, dest, on_done
        self.items = [session.items[i] for i in ids]
        self.with_jpeg = with_jpeg
        self.total, self.done, self.finished, self.cancelled = len(self.items), 0, False, False
        self.errors: list[str] = []
        self.error: str | None = None
        self.names: dict[str, str] = {}     # photo id -> file name in the folder
        self.opened = False
        need = sum(i["size"] for i in self.items)
        os.makedirs(dest, exist_ok=True)
        free = shutil.disk_usage(dest).free
        if free < need * 1.05 + 500e6:
            raise ValueError(f"Not enough space there: these photos need {need / 1e9:.1f} GB and {free / 1e9:.1f} GB is free.")
        threading.Thread(target=self._run, daemon=True).start()

    def status(self) -> dict:
        return {"total": self.total, "done": self.done, "finished": self.finished, "cancelled": self.cancelled,
                "errors": self.errors[:20], "failed": len(self.errors), "error": self.error, "dest": self.dest,
                "opened": self.opened}

    def _run(self):
        for it in self.items:
            if self.cancelled:
                break
            try:
                self.names[it["id"]] = self._copy(it)
            except OSError as e:
                self.errors.append(f"{it['name']}: {e.strerror or e}")
                if not os.path.isdir(self.s.root) or not os.path.isdir(self.dest):
                    self.error = "The card or drive was disconnected."
                    self.done += 1
                    break
            self.done += 1
        try:
            self.on_done(self)
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
        self.finished = True

    def _copy(self, it) -> str:
        files = [os.path.join(self.s.root, it["rel"])]
        if self.with_jpeg and it["jpg"]:
            files.append(os.path.join(self.s.root, it["jpg"]))
        stem = os.path.splitext(it["name"])[0]
        n = 0
        while True:     # cards number their files round and round, so a different photo can have the same name
            base = f"{stem}-{n}" if n else stem
            pairs = [(f, os.path.join(self.dest, base + os.path.splitext(f)[1])) for f in files]
            if all(not os.path.exists(d) or self._same(f, d) for f, d in pairs):
                break
            n += 1
        for f, d in pairs:
            if os.path.exists(d):
                continue        # copied before
            part = os.path.join(self.dest, f".{os.path.basename(d)}.part")
            try:
                shutil.copy2(f, part)
                if os.path.getsize(part) != os.path.getsize(f):
                    raise OSError("the copy is incomplete")
                os.replace(part, d)
            finally:
                if os.path.exists(part):
                    os.remove(part)
        return os.path.basename(pairs[0][1])

    @staticmethod
    def _same(a: str, b: str) -> bool:
        x, y = os.stat(a), os.stat(b)
        return x.st_size == y.st_size and abs(x.st_mtime - y.st_mtime) <= 2


def memory_cards() -> list[dict]:
    """Connected cards: volumes with a camera's DCIM folder."""
    out = []
    base = "/Volumes" if sys.platform == "darwin" else os.environ.get("SPEKTRA_VOLUMES", "/nonexistent")
    try:
        for name in sorted(os.listdir(base)):
            p = os.path.join(base, name)
            if not name.startswith(".") and os.path.isdir(os.path.join(p, "DCIM")):
                out.append({"path": p, "name": name})
    except OSError:
        pass
    return out
