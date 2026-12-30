"""Foxden (formerly Spektra Gallery AI) - fast gallery / batch editor on top of spektrafilm.

Run:  python server.py [--port 8765] [--no-browser] [folder]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import contextlib
import copy
import glob
import hashlib
import io
import json
import multiprocessing as mp
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cull  # noqa: E402
import denoise  # noqa: E402
import engine  # noqa: E402
import feedback  # noqa: E402
import flux  # noqa: E402
import gemini  # noqa: E402
import report  # noqa: E402
import updater  # noqa: E402
import workers  # noqa: E402

APP_NAME = "Foxden"
# The app was called Spektra Gallery AI until 1.9. Its folders keep that name on purpose: they hold everyone's
# edits, ratings and presets, and the updater inside every installed .app looks there.
APP_DIR = os.path.expanduser("~/Library/Application Support/SpektraGalleryAI")
ORIG_APP_DIR = os.path.expanduser("~/Library/Application Support/SpektraGallery")
CACHE_ROOT = os.path.expanduser("~/Library/Caches/SpektraGalleryAI")
STATIC = os.path.join(HERE, "static")
os.makedirs(os.path.join(APP_DIR, "catalogs"), exist_ok=True)
os.makedirs(CACHE_ROOT, exist_ok=True)
GEN_DIR = os.path.join(APP_DIR, "generated")   # chosen and candidate Gemini fills (kept: edits reference them)
os.makedirs(GEN_DIR, exist_ok=True)


def exports_folder(folder: str) -> str:
    """Where exports go unless you choose a place. Folders exported under the app's old name keep using theirs."""
    old = os.path.join(folder, "Spektra Exports")
    return old if os.path.isdir(old) else os.path.join(folder, f"{APP_NAME} Exports")


def _sha(s: str, n: int = 16) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:n]


def _atomic_write_json(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def _read_json(path: str, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception:
        # can't be read: keep a copy, because the next save replaces the file
        with contextlib.suppress(OSError):
            if not os.path.exists(path + ".damaged"):
                shutil.copy2(path, path + ".damaged")
        return default


# --------------------------------------------------------------------------
# app state

TOTAL_RAM_GB = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9


def make_pool(n: int) -> cf.ProcessPoolExecutor:
    """Worker pool whose processes exit by themselves if this app quits or crashes."""
    return cf.ProcessPoolExecutor(max_workers=n, mp_context=mp.get_context("spawn"),
                                  initializer=workers.init_worker, initargs=(os.getpid(),))


def import_workers() -> int:
    # each import worker peaks around 1-1.5 GB now; leave plenty of room for everything else
    return max(1, min(4, (os.cpu_count() or 4) - 2, int(TOTAL_RAM_GB // 5)))


def performance_cores() -> int:
    """Performance cores of the Apple chip (the efficiency cores are left for the app itself)."""
    try:
        n = int(subprocess.run(["sysctl", "-n", "hw.perflevel0.physicalcpu"], capture_output=True, text=True,
                               timeout=5).stdout.strip())
        if n > 0:
            return n
    except Exception:  # noqa: BLE001  (not macOS, or an Intel Mac)
        pass
    return max(1, (os.cpu_count() or 2) - 2)


PERF_CORES = performance_cores()


def free_memory_gb() -> float | None:
    """Memory macOS can hand out right now without swapping (None if unknown)."""
    try:
        import psutil
        return psutil.virtual_memory().available / 1e9
    except Exception:  # noqa: BLE001
        return None
EXPORT_GB_PER_CORE = 3.0   # one export process at its peak: a 1792 px simulation tile, or a decode


def max_export_workers() -> int:
    """How many export processes fit: one per performance core, as far as memory allows."""
    return max(1, min(PERF_CORES, int((TOTAL_RAM_GB - 6) // EXPORT_GB_PER_CORE)))


def export_workers(prefs: "Prefs") -> int:
    n = prefs.data.get("export_cores")   # None: automatic (all that fit)
    return max_export_workers() if not n else max(1, min(max_export_workers(), int(n)))


class Updates:
    """In-app updates: what is running, what is published, and installing it."""
    REMIND = 24 * 3600   # seconds until an update the user put off is offered again

    def __init__(self):
        self.lock = threading.Lock()
        self.current = updater.read_version(HERE)
        self.latest = None      # (manifest, raw, signature)
        self.installed = None   # version waiting for a restart
        self.checked = 0.0

    def status(self) -> dict:
        m = self.latest[0] if self.latest else None
        newer = bool(m) and updater.vkey(m["version"]) > updater.vkey(self.installed or self.current)
        return {"current": self.current, "installed": self.installed,
                "available": m["version"] if newer else None, "notes": m.get("notes", []) if newer else [],
                "full_download": m.get("download_page", "") if newer and int(m.get("runtime", 1)) > updater.RUNTIME else None}

    def prompt(self, later: dict) -> bool:
        """Whether to offer the published version now. `later` is the version last put off, and when."""
        version = self.status()["available"]
        if not version:
            return False
        waited = time.time() - float(later.get("at", 0))
        return later.get("version") != version or not 0 <= waited < self.REMIND

    def check(self, force: bool = False) -> dict:
        with self.lock:
            if force or time.time() - self.checked > 3600:
                self.latest = updater.fetch_latest()
                self.checked = time.time()
            return self.status()

    def install(self) -> dict:
        with self.lock:
            st = self.status()
            if not st["available"]:
                return st
            if st["full_download"] is not None:
                raise ValueError("This update needs a full download of the app.")
            updater.install(*self.latest)
            self.installed = st["available"]
            return self.status()


UPDATER = Updates()


def restart_app(app) -> None:
    """Quit (saving the catalog) and reopen the app, which then starts the new version."""
    bundle = os.environ.get("SPEKTRA_BUNDLE", "")
    if bundle.endswith(".app"):
        subprocess.Popen(["/bin/sh", "-c", 'while kill -0 "$1" 2>/dev/null; do sleep 0.2; done; open "$2"',
                          "sh", str(os.getpid()), bundle], start_new_session=True)

    def go():
        time.sleep(0.4)   # let the reply reach the page first
        if WINDOW is not None:
            WINDOW.destroy()
            time.sleep(8)
        _shutdown(app)
        os._exit(0)
    threading.Thread(target=go, daemon=True).start()


class Prefs:
    path = os.path.join(APP_DIR, "prefs.json")

    def __init__(self):
        if not os.path.exists(self.path):  # first run of the AI edition: bring over presets & recent folders
            orig = _read_json(os.path.join(ORIG_APP_DIR, "prefs.json"), None)
            if orig:
                _atomic_write_json(self.path, {k: orig[k] for k in ("recent", "presets", "last_export") if k in orig})
        self.data = _read_json(self.path, {"recent": [], "presets": [], "last_export": {}})
        self.lock = threading.Lock()

    def save(self):
        with self.lock:
            _atomic_write_json(self.path, self.data)


class PreviewCache:
    """Keeps the previews in ~/Library/Caches from growing without limit.

    Each folder of photos has its own cache directory, rebuilt from the originals when it is missing.
    Only those directories are ever removed, and never the one for the folder that is open.
    """
    LIMIT = 15_000_000_000          # bytes, for all folders together
    MAX_AGE = 30 * 86400            # seconds since the folder was last open
    NAME = re.compile(r"[0-9a-f]{16}")

    def __init__(self, root: str = CACHE_ROOT):
        self.root = root
        self.lock = threading.RLock()   # held while a folder opens, so its cache can't vanish midway
        self.busy: set[str] = set()     # caches an import is still writing to

    @staticmethod
    def touch(cache: str) -> None:
        with open(os.path.join(cache, ".used"), "w"):
            pass

    def folders(self) -> list[dict]:
        out = []
        for e in os.scandir(self.root):
            if not self.NAME.fullmatch(e.name) or not e.is_dir(follow_symlinks=False):
                continue
            size = 0
            try:
                for f in os.scandir(e.path):
                    size += f.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            try:
                used = os.stat(os.path.join(e.path, ".used")).st_mtime
            except OSError:     # from before this file existed
                used = e.stat().st_mtime
            out.append({"path": e.path, "size": size, "used": used})
        return sorted(out, key=lambda d: d["used"])

    def _remove(self, path: str, current) -> bool:
        with self.lock:
            if path == current() or path in self.busy:
                return False
            gone = os.path.join(self.root, f".removing-{os.path.basename(path)}-{time.time_ns()}")
            try:
                os.rename(path, gone)
            except OSError:
                return False
        shutil.rmtree(gone, ignore_errors=True)
        return True

    def tidy(self, current) -> int:
        """Remove caches not used for a month, then the least recently used ones over the limit."""
        for e in os.scandir(self.root):     # left over if the app quit while removing
            if e.name.startswith(".removing-"):
                shutil.rmtree(e.path, ignore_errors=True)
        items, freed, now = self.folders(), 0, time.time()
        total = sum(d["size"] for d in items)
        for d in items:
            if (now - d["used"] > self.MAX_AGE or total > self.LIMIT) and self._remove(d["path"], current):
                total -= d["size"]
                freed += d["size"]
        if freed:
            print(f"Removed {freed / 1e9:.1f} GB of old previews", flush=True)
        return freed

    def clear(self, current) -> int:
        return sum(d["size"] for d in self.folders() if self._remove(d["path"], current))

    def usage(self, current) -> dict:
        items = self.folders()
        here = sum(d["size"] for d in items if d["path"] == current())
        return {"open": here, "other": sum(d["size"] for d in items) - here}


CACHE = PreviewCache()


class Catalog:
    """Per-folder catalog: settings, ratings, flags and cached previews."""

    def __init__(self, folder: str, only: list[str] | None = None, everything: bool = False):
        self.folder = os.path.abspath(folder)
        key = _sha(self.folder)
        self.path = os.path.join(APP_DIR, "catalogs", key + ".json")
        self.cache = os.path.join(CACHE_ROOT, key)
        os.makedirs(self.cache, exist_ok=True)
        CACHE.touch(self.cache)
        data = _read_json(self.path, {})
        self.images: dict[str, dict] = data.get("images", {})
        # photos chosen on the Cull screen (paths relative to the folder); None: every photo in the folder
        self.include: list[str] | None = data.get("include")
        # edited photos whose file isn't there now, by name: their edits come back when the file does
        self.missing: dict[str, dict] = data.get("missing", {})
        self.lock = threading.RLock()
        self.save_lock = threading.Lock()
        self._dirty = False
        if everything:
            self.include = None
        elif only is not None:
            self.include_only(only)
        self.scan()

    def prefix(self, iid: str) -> str:
        return os.path.join(self.cache, iid)

    @staticmethod
    def _worked_on(im: dict) -> bool:
        return bool(im.get("rating") or im.get("flag")
                    or engine.normalize_settings(im.get("settings")) != engine.normalize_settings({}))

    def include_only(self, names: list[str]) -> None:
        """Show just these photos, plus any already prepared, edited or marked here, so no work is ever dropped."""
        with self.lock:
            if self.include is None:
                kept = [im["name"] for im in self.images.values()
                        if im.get("status") == "ready" or self._worked_on(im)] + list(self.missing)
            else:
                kept = self.include
            self.include = sorted(set(kept) | set(names), key=str.lower)
            self._dirty = True

    def list_files(self) -> list[str]:
        if self.include is not None:
            return [n for n in self.include if os.path.isfile(os.path.join(self.folder, n))]
        # photos in subfolders are only here because they were chosen on the Cull screen: keep them and their edits
        inner = [name for name in dict.fromkeys([im["name"] for im in self.images.values()] + list(self.missing))
                 if os.sep in name and os.path.isfile(os.path.join(self.folder, name))]
        files = []
        for name in sorted(os.listdir(self.folder), key=str.lower):
            if name.startswith("."):
                continue
            p = os.path.join(self.folder, name)
            ext = os.path.splitext(name)[1].lower()
            if os.path.isfile(p) and ext in engine.ALL_EXT:
                files.append(name)
        # prefer RAW over same-named JPEG sidecars
        stems_with_raw = {os.path.splitext(n)[0].lower() for n in files
                          if os.path.splitext(n)[1].lower() in engine.RAW_EXT}
        return [n for n in files if os.path.splitext(n)[1].lower() in engine.RAW_EXT
                or os.path.splitext(n)[0].lower() not in stems_with_raw] + inner

    def scan(self):
        files = self.list_files()
        with self.lock:
            by_name = {v["name"]: k for k, v in self.images.items()}
            seen = set()
            for name in files:
                p = os.path.join(self.folder, name)
                st = os.stat(p)
                sig = f"{name}|{st.st_size}|{int(st.st_mtime)}"
                iid = by_name.get(name)
                if iid is None and name in self.missing:    # it's back, with its edits
                    im = self.missing.pop(name)
                    iid = im["id"]
                    self.images[iid] = im
                if iid is None:
                    iid = _sha(sig, 12)
                    self.images[iid] = {"id": iid, "name": name, "sig": sig, "status": "pending",
                                        "settings": engine.normalize_settings({}), "rating": 0, "flag": 0,
                                        "mtime": st.st_mtime, "thumb_v": 0}
                else:
                    im = self.images[iid]
                    im["settings"] = engine.normalize_settings(im.get("settings"))
                    if im.get("sig") != sig or not os.path.exists(self.prefix(iid) + "_preview.npy"):
                        im["sig"] = sig
                        im["status"] = "pending"
                    elif im.get("status") != "ready":
                        im["status"] = "pending"
                seen.add(self.images[iid]["id"])
            for iid in list(self.images):
                if iid not in seen:
                    im = self.images.pop(iid)
                    if self._worked_on(im):
                        self.missing[im["name"]] = im
            self.order = sorted(self.images, key=lambda k: self.images[k]["name"].lower())
            self._dirty = True

    def public(self, iid: str) -> dict:
        im = self.images[iid]
        return {k: im.get(k) for k in ("id", "name", "status", "settings", "rating", "flag", "w", "h",
                                        "auto_ev", "thumb_v", "error", "src_w", "src_h")}

    def save(self, force=False):
        with self.save_lock:        # one at a time: they write the same file
            with self.lock:
                if not (self._dirty or force):
                    return
                # a copy, because edits go on while this is written
                data = {"folder": self.folder, "images": {iid: dict(im) for iid, im in self.images.items()}}
                if self.include is not None:
                    data["include"] = self.include
                if self.missing:
                    data["missing"] = dict(self.missing)
                self._dirty = False
            try:
                _atomic_write_json(self.path, data)
            except Exception:
                self._dirty = True      # e.g. disk full: keep trying, the edits are only in memory
                raise

    def mark(self):
        self._dirty = True


class App:
    def __init__(self):
        self.prefs = Prefs()
        self.catalog: Catalog | None = None
        self.open_lock = threading.RLock()      # held while the open folder changes, and while edits are taken in
        self.seq = 0
        self.changed: dict[str, int] = {}        # image id -> seq
        self.cond = threading.Condition()
        ctx = mp.get_context("spawn")
        self.preview_pool = make_pool(2)
        self.export_pool = make_pool(export_workers(self.prefs))
        self.exports = Exporter(self)
        self.cull: cull.CullSession | None = None
        self.cull_import: cull.ImportJob | None = None
        self.cull_lock = threading.Lock()
        self.import_pool: cf.ProcessPoolExecutor | None = None
        self.import_ctx = ctx
        self.accurate_tokens: dict[str, tuple[int, cf.Future]] = {}
        self.accurate_lock = threading.Lock()
        self.thumb_q: "queue.Queue[str]" = queue.Queue()
        self.thumb_pending: set[str] = set()
        self.jobs: dict[str, dict] = {}
        self.heal_locks: dict[str, threading.Lock] = {}
        self.nr_locks: dict[str, threading.Lock] = {}
        self.jobs_lock = threading.Lock()
        threading.Thread(target=self._thumb_loop, daemon=True).start()
        threading.Thread(target=self._save_loop, daemon=True).start()
        threading.Thread(target=self._tidy_cache, daemon=True).start()
        # warm worker processes (imports + numba JIT) in the background
        for _ in range(2):
            self.preview_pool.submit(workers.warmup)
        threading.Thread(target=lambda: engine.bake_lut(engine.normalize_settings({})), daemon=True).start()
        # load the AI Remove model now (~3 s) so the first stroke doesn't wait for it
        threading.Thread(target=self._warm_lama, daemon=True).start()

    @staticmethod
    def _warm_lama():
        try:
            engine._lama_session()
        except Exception:  # noqa: BLE001  (model missing: reported when the tool is used)
            pass
        with contextlib.suppress(Exception):
            denoise.warmup()

    # -- change feed -------------------------------------------------------
    def bump(self, iid: str):
        with self.cond:
            self.seq += 1
            self.changed[iid] = self.seq
            self.cond.notify_all()

    def bump_jobs(self):
        with self.cond:
            self.seq += 1
            self.cond.notify_all()

    # -- folders -------------------------------------------------------------
    def cache_dir(self) -> str | None:
        return self.catalog.cache if self.catalog else None

    def _tidy_cache(self):
        time.sleep(15)      # after startup work, and after the last folder has reopened
        try:
            CACHE.tidy(self.cache_dir)
        except Exception:
            traceback.print_exc()

    def open_folder(self, folder: str, only: list[str] | None = None, marks: dict | None = None,
                    everything: bool = False):
        """Open a folder in the Library. ``only``: add just these photos to it. ``marks``: ratings and flags by name."""
        folder = os.path.abspath(os.path.expanduser(folder))
        if not os.path.isdir(folder):
            raise ValueError(f"Not a folder: {folder}")
        with self.open_lock:
            if self.catalog:
                self.catalog.save(force=True)
            if self.import_pool:        # what isn't prepared yet is started again when that folder is opened
                self.import_pool.shutdown(wait=False, cancel_futures=True)
                self.import_pool = None
            with CACHE.lock:
                cat = Catalog(folder, only, everything)
                for im in cat.images.values():      # carry over what was decided while culling
                    for k, v in (marks or {}).get(im["name"], {}).items():
                        if v and not im.get(k):
                            im[k] = v
                self.catalog = cat
        with self.cond:
            self.changed.clear()
            self.seq += 1
            self.cond.notify_all()
        rec = [f for f in self.prefs.data.get("recent", []) if f != folder]
        self.prefs.data["recent"] = [folder] + rec[:9]
        self.prefs.save()
        pending = [iid for iid in cat.order if cat.images[iid]["status"] != "ready"]
        for iid in cat.order:
            if cat.images[iid]["status"] == "ready" and not os.path.exists(cat.prefix(iid) + "_thumb.jpg"):
                self.queue_thumb(iid)
        if pending:
            self._start_import(cat, pending)
        return cat

    def unprepared(self, folder: str) -> dict | None:
        """For a folder about to be opened: how many photos would need previews, if that is a long wait."""
        folder = os.path.abspath(os.path.expanduser(folder))
        if not os.path.isdir(folder) or (self.catalog and self.catalog.folder == folder):
            return None
        if _read_json(os.path.join(APP_DIR, "catalogs", _sha(folder) + ".json"), {}).get("images"):
            return None         # opened before: carry on as it was
        n = sum(os.path.splitext(f)[1].lower() in engine.ALL_EXT and not f.startswith(".") for f in os.listdir(folder))
        return {"count": n} if n > 40 or (not n and os.path.isdir(os.path.join(folder, "DCIM"))) else None

    # -- cull & import -------------------------------------------------------
    def cull_open(self, root: str) -> "cull.CullSession":
        root = os.path.abspath(os.path.expanduser(root))
        if not os.path.isdir(root):
            raise ValueError("That card or folder isn't connected.")
        with self.cull_lock:
            old = self.cull
            if old and old.root == root and not old.closed and not old.gone:
                return old
            if self.cull_import and not self.cull_import.finished:
                raise ValueError("Photos are still being copied. Wait for that to finish first.")
            if old:
                old.close()
                CACHE.busy.discard(old.cache)
            # each process peaks around 0.5 GB
            n = max(1, min(4, (os.cpu_count() or 4) - 2, int(TOTAL_RAM_GB // 4)))
            with CACHE.lock:
                s = self.cull = cull.CullSession(root, APP_DIR, CACHE_ROOT, make_pool, n)
                CACHE.busy.add(s.cache)
                CACHE.touch(s.cache)
        rec = [f for f in self.prefs.data.get("cull_recent", []) if f != root]
        self.prefs.data["cull_recent"] = [root] + rec[:5]
        self.prefs.save()
        return s

    def cull_session(self) -> "cull.CullSession":
        if not self.cull or self.cull.closed:
            raise ValueError("No card or folder is open for culling")
        return self.cull

    def cull_do_import(self, body: dict) -> dict:
        s = self.cull_session()
        ids = [i for i in body.get("ids", []) if i in s.items and s.items[i]["status"] != "error"]
        if not ids:
            raise ValueError("No photos to import")
        if self.cull_import and not self.cull_import.finished:
            raise ValueError("Photos are already being copied")

        def finish(names: dict[str, str], folder: str, only: bool):
            if not names:
                return
            marks = {n: {"rating": s.items[i]["rating"], "flag": s.items[i]["flag"]} for i, n in names.items()}
            known = _read_json(os.path.join(APP_DIR, "catalogs", _sha(folder) + ".json"), {})
            self.open_folder(folder, list(names.values()) if only or known.get("include") is not None else None, marks)
            s.mark({i: {"imported": True} for i in names})

        if body.get("mode") == "place":     # edit the photos where they are
            finish({i: s.items[i]["rel"] for i in ids}, s.root, True)
            return {"opened": True}
        dest = os.path.abspath(os.path.expanduser(str(body.get("dest") or "").strip() or "."))
        if not str(body.get("dest") or "").strip():
            raise ValueError("Choose where to copy the photos")
        if dest == s.root or dest.startswith(os.path.join(s.root, "")):
            raise ValueError("Choose a folder outside the one you are importing from")

        def copied(job):
            finish(job.names, dest, False)
            job.opened = bool(job.names)

        self.cull_import = cull.ImportJob(s, ids, dest, bool(body.get("jpeg")), copied)
        self.prefs.data["cull_import"] = {"parent": os.path.dirname(dest), "jpeg": bool(body.get("jpeg"))}
        self.prefs.save()
        return self.cull_import.status()

    def _start_import(self, cat: Catalog, ids: list[str]):
        n = import_workers()
        pool = make_pool(n)
        self.import_pool = pool
        CACHE.busy.add(cat.cache)
        remaining = {"n": len(ids)}
        broken: list[str] = []      # lost because some file crashed a worker: retried in isolation

        def finished():
            pool.shutdown(wait=False)
            if broken:
                self._import_isolated(cat, sorted(broken, key=cat.order.index), n)
            else:
                CACHE.busy.discard(cat.cache)

        def done(iid, fut):
            im = cat.images.get(iid)
            if im is not None:
                try:
                    self._import_ready(cat, iid, fut.result())
                except cf.CancelledError:       # another folder was opened
                    im["status"] = "pending"
                except cf.BrokenExecutor:
                    broken.append(iid)
                except Exception as e:  # noqa: BLE001
                    self._import_failed(cat, iid, f"{type(e).__name__}: {e}")
            remaining["n"] -= 1
            if remaining["n"] == 0:
                # on its own thread: a broken pool reports here while holding the lock shutdown() needs
                threading.Thread(target=finished, daemon=True).start()

        for iid in ids:
            im = cat.images[iid]
            im["status"] = "importing"
            try:
                fut = pool.submit(workers.import_one, os.path.join(cat.folder, im["name"]), cat.prefix(iid))
            except (cf.BrokenExecutor, RuntimeError) as e:  # a worker already crashed while we were still queueing
                fut = cf.Future()
                fut.set_exception(e if isinstance(e, cf.BrokenExecutor) else cf.CancelledError())   # (or: it was closed)
            fut.add_done_callback(lambda f, iid=iid: done(iid, f))
            self.bump(iid)

    def _import_ready(self, cat: Catalog, iid: str, meta: dict):
        im = cat.images[iid]
        # variants made from an earlier version of this file
        for end in ("_h" + "?" * 12 + "_*", "_n" + "?" * 12 + "_*", "_ai*", "_full.npy"):
            for p in glob.glob(glob.escape(cat.prefix(iid)) + end):
                with contextlib.suppress(OSError):
                    os.remove(p)
        with cat.lock:
            im.update(meta)
            im["status"] = "ready"
            im.pop("error", None)
            cat.mark()
        self.queue_thumb(iid)

    def _import_failed(self, cat: Catalog, iid: str, msg: str):
        report.note("Photo not prepared", f"{cat.images[iid]['name']}: {msg}")
        cat.images[iid]["status"] = "error"
        cat.images[iid]["error"] = msg
        cat.mark()
        self.bump(iid)

    def _import_isolated(self, cat: Catalog, ids: list[str], n: int):
        """Finish an import after a worker crash: one photo at a time per worker process, so a file
        that crashes the RAW decoder only fails itself."""
        todo: "queue.Queue[str]" = queue.Queue()
        for iid in ids:
            todo.put(iid)

        def run():
            pool = make_pool(1)
            while self.catalog is cat:
                try:
                    iid = todo.get_nowait()
                except queue.Empty:
                    break
                try:
                    src = os.path.join(cat.folder, cat.images[iid]["name"])
                    self._import_ready(cat, iid, pool.submit(workers.import_one, src, cat.prefix(iid)).result())
                except cf.BrokenExecutor:
                    self._import_failed(cat, iid, "This file crashes the RAW decoder (it may be damaged)")
                    pool.shutdown(wait=False)
                    pool = make_pool(1)
                except Exception as e:  # noqa: BLE001
                    self._import_failed(cat, iid, f"{type(e).__name__}: {e}")
            pool.shutdown(wait=False)

        for _ in range(n):
            threading.Thread(target=run, daemon=True).start()

    # -- thumbnails ------------------------------------------------------------
    def queue_thumb(self, iid: str):
        if iid in self.thumb_pending:
            return
        self.thumb_pending.add(iid)
        self.thumb_q.put(iid)

    def _thumb_loop(self):
        from PIL import Image
        while True:
            iid = self.thumb_q.get()
            self.thumb_pending.discard(iid)
            cat = self.catalog
            if cat is None or iid not in cat.images:
                continue
            im = cat.images[iid]
            if im.get("status") != "ready":
                continue
            try:
                small = np.load(self.variant_prefix(cat, iid, im["settings"].get("heal")) + "_thumb.npy")
                with contextlib.redirect_stdout(io.StringIO()):
                    out = engine.render_thumb(small, engine.normalize_settings(im["settings"]), im.get("auto_ev", 0.0))
                tmp = cat.prefix(iid) + "_thumb.tmp.jpg"
                Image.fromarray(engine.to_uint8(out)).save(tmp, "JPEG", quality=88)
                os.replace(tmp, cat.prefix(iid) + "_thumb.jpg")
                im["thumb_v"] = int(im.get("thumb_v", 0)) + 1
                cat.mark()
            except Exception:
                with contextlib.suppress(Exception):
                    traceback.print_exc()
            self.bump(iid)

    def _save_loop(self):
        while True:
            time.sleep(1.0)
            try:
                if self.catalog:
                    self.catalog.save()
            except Exception:
                with contextlib.suppress(Exception):   # the log can fail too when the disk is full
                    traceback.print_exc()

    # -- settings ---------------------------------------------------------------
    def _elsewhere(self, body: dict, change) -> bool:
        """An edit made in a folder that isn't the open one any more (an import opens one by itself): save it there."""
        folder = body.get("folder")
        if not folder or (self.catalog and self.catalog.folder == folder):
            return False
        path = os.path.join(APP_DIR, "catalogs", _sha(folder) + ".json")
        data = _read_json(path, {})
        for iid, im in data.get("images", {}).items():
            change(iid, im)
        if data.get("images"):
            _atomic_write_json(path, data)
        return True

    def update_settings(self, body: dict) -> dict:
        with self.open_lock:
            new = body.get("settings_by_id", {})
            if self._elsewhere(body, lambda iid, im: iid in new and im.update(settings=engine.normalize_settings(new[iid]))):
                return {"settings": {}}
            return self._update_settings(body)

    def _update_settings(self, body: dict) -> dict:
        cat = self._cat()
        out = {}
        with cat.lock:
            if "settings_by_id" in body:
                items = body["settings_by_id"].items()
                for iid, s in items:
                    if iid in cat.images:
                        cat.images[iid]["settings"] = engine.normalize_settings(s)
                        out[iid] = cat.images[iid]["settings"]
            else:
                patch = body.get("patch", {})
                for iid in body.get("ids", []):
                    if iid in cat.images:
                        s = cat.images[iid]["settings"]
                        for k, v in patch.items():
                            if k in engine.DEFAULTS:
                                s[k] = copy.deepcopy(v)
                        cat.images[iid]["settings"] = engine.normalize_settings(s)
                        out[iid] = cat.images[iid]["settings"]
            cat.mark()
        for iid in out:
            self.queue_thumb(iid)
            self.bump(iid)
        return {"settings": out}

    def update_meta(self, body: dict):
        with self.open_lock:
            new = {k: int(body[k]) for k in ("rating", "flag") if k in body}
            if self._elsewhere(body, lambda iid, im: iid in body.get("ids", []) and im.update(new)):
                return {"ok": True}
            return self._update_meta(body)

    def _update_meta(self, body: dict):
        cat = self._cat()
        with cat.lock:
            for iid in body.get("ids", []):
                im = cat.images.get(iid)
                if not im:
                    continue
                for k in ("rating", "flag"):
                    if k in body:
                        im[k] = int(body[k])
                self.bump(iid)
            cat.mark()
        return {"ok": True}

    # -- AI remove: healed variants of the cached previews ---------------------
    def variant_prefix(self, cat: Catalog, iid: str, heal) -> str:
        """Cache prefix for this image with the given removals applied (built on first use)."""
        heal = engine._clean_heal(heal)
        base = cat.prefix(iid)
        if not heal:
            return base
        vp = f"{base}_h{engine.heal_hash(heal)}"
        if os.path.exists(vp + "_halo.npy"):
            return vp
        with self.heal_locks.setdefault(iid, threading.Lock()):
            if not os.path.exists(vp + "_halo.npy"):
                # incremental: start from the longest already-built prefix of these removals, so a
                # new stroke only runs the AI once instead of re-running every earlier stroke
                start, src = 0, base
                for k in range(len(heal) - 1, 0, -1):
                    pk = f"{base}_h{engine.heal_hash(heal[:k])}"
                    if os.path.exists(pk + "_halo.npy"):
                        start, src = k, pk
                        break
                prev = np.load(src + "_preview.npy").astype(np.float32)
                healed = engine.apply_heal(prev, heal[start:])
                np.save(vp + "_preview.npy", healed.astype(np.float16))
                np.save(vp + "_thumb.npy", engine.resize_long(healed, engine.THUMB_LONG).astype(np.float32))
                np.save(vp + "_halo.npy", engine.halo_source(healed).astype(np.float16))
        return vp

    # -- noise reduction: denoised variants of the cached previews ----------------
    NR_KEEP = 6     # denoised previews kept per photo (about 20 MB each), for undo and before/after

    def source_prefix(self, cat: Catalog, iid: str, settings: dict) -> str:
        """Cache prefix of the image that goes into the film simulation: removals, then noise reduction."""
        base = self.variant_prefix(cat, iid, settings.get("heal"))
        k = denoise.key(settings)
        if not k:
            return base
        vp = f"{base}_n{k}"
        with self.nr_locks.setdefault(iid, threading.Lock()):
            if os.path.exists(vp + "_halo.npy"):
                os.utime(vp + "_halo.npy")
                return vp
            lin = np.load(base + "_preview.npy").astype(np.float32)
            ai = self._ai_preview(cat, iid, base, lin) if denoise.params(settings)["nr_ai"] else None
            out = denoise.apply(lin, settings, ai)
            np.save(vp + "_preview.npy", out.astype(np.float16))
            np.save(vp + "_halo.npy", engine.halo_source(out).astype(np.float16))
            old = glob.glob(glob.escape(cat.prefix(iid)) + "*_n*_halo.npy")
            for p in sorted(old, key=os.path.getmtime)[:-self.NR_KEEP]:
                for end in ("_halo.npy", "_preview.npy"):
                    with contextlib.suppress(OSError):
                        os.remove(p[:-len("_halo.npy")] + end)
        return vp

    def _ai_preview(self, cat: Catalog, iid: str, base: str, lin: np.ndarray) -> np.ndarray:
        """Full-strength AI denoise of a cached preview, kept so the amount can change without running it again."""
        end = f"_ai{denoise.AI_VERSION}.npy"
        with contextlib.suppress(OSError, ValueError):
            return np.load(base + end).astype(np.float32)
        # after a new removal, only the part that changed runs again
        known = None
        others = [p for p in glob.glob(glob.escape(cat.prefix(iid)) + "*" + end) if os.path.exists(p[:-len(end)] + "_preview.npy")]
        if others:
            p = max(others, key=os.path.getmtime)
            known = (np.load(p[:-len(end)] + "_preview.npy").astype(np.float32), np.load(p).astype(np.float32))
        ai = denoise.ai_denoise(lin, known)
        np.save(base + end, ai.astype(np.float16))
        for p in sorted(others, key=os.path.getmtime)[:-1]:
            with contextlib.suppress(OSError):
                os.remove(p)
        return ai

    def noise_view(self, body: dict) -> dict:
        """Before and after noise reduction at full resolution, for the 100% window."""
        import base64
        cat = self._cat()
        im = cat.images[body["id"]]
        full = cat.prefix(im["id"]) + "_full.npy"
        for p in glob.glob(os.path.join(glob.escape(cat.cache), "*_full.npy")):
            if p != full:       # only the photo being looked at: these are large
                with contextlib.suppress(OSError):
                    os.remove(p)
        size = [max(64, min(3000, int(v))) for v in body.get("size", (900, 600))]
        args = (workers.noise_view, os.path.join(cat.folder, im["name"]), full, body.get("settings") or im["settings"],
                im.get("auto_ev", 0.0), float(body.get("u", 0.5)), float(body.get("v", 0.5)), tuple(size))
        try:
            r = self.preview_pool.submit(*args).result(timeout=180)
        except cf.process.BrokenProcessPool:
            self.preview_pool = make_pool(2)
            r = self.preview_pool.submit(*args).result(timeout=180)
        for k in ("before", "after"):
            r[k] = "data:image/jpeg;base64," + base64.b64encode(r[k]).decode()
        return r

    # -- generative fill (Gemini) ----------------------------------------------
    def gen_status(self) -> dict:
        d = self.prefs.data
        g_ok, f_ok = bool(gemini.get_key()), bool(flux.get_key())
        provider = d.get("gen_provider") or ("flux" if f_ok and not g_ok else "gemini")
        return {"provider": provider, "configured": f_ok if provider == "flux" else g_ok,
                "gemini_configured": g_ok, "flux_configured": f_ok,
                "model": d.get("gemini_model", gemini.DEFAULT_MODEL),
                "variations": int(d.get("gemini_variations", 3)), "models": d.get("gemini_models", []),
                "labels": {**gemini.MODEL_LABELS, flux.MODEL: flux.LABEL}, "flux_model": flux.MODEL,
                "from_env": bool(os.environ.get("GEMINI_API_KEY")), "flux_from_env": bool(os.environ.get("BFL_API_KEY"))}

    def gen_set_flux_key(self, key: str) -> dict:
        flux.check_key(key)          # validates via the credits endpoint, spends nothing
        flux.set_key(key)
        if not gemini.get_key():
            self.prefs.data["gen_provider"] = "flux"
            self.prefs.save()
        return self.gen_status()

    def gen_set_key(self, key: str) -> dict:
        models = gemini.list_image_models(key.strip())   # validates the key before saving it
        gemini.set_key(key)
        self.prefs.data["gemini_models"] = models
        if models and self.prefs.data.get("gemini_model") not in models:
            self.prefs.data["gemini_model"] = models[0]
        self.prefs.save()
        return self.gen_status()

    def genfill(self, body: dict) -> dict:
        import base64
        import uuid
        from PIL import Image
        provider = self.gen_status()["provider"]
        key = flux.get_key() if provider == "flux" else gemini.get_key()
        if not key:
            name = "FLUX (Black Forest Labs)" if provider == "flux" else "Gemini"
            raise ValueError(f"Add your {name} API key first (AI Remove → ⚙︎ AI services).")
        cat = self._cat()
        iid = body["id"]
        stroke = engine._clean_heal([body["stroke"]])[0]
        prompt = str(body.get("prompt", ""))[:500]
        n = max(1, min(4, int(body.get("n") or self.prefs.data.get("gemini_variations", 3))))
        model = flux.MODEL if provider == "flux" else (body.get("model") or self.prefs.data.get("gemini_model", gemini.DEFAULT_MODEL))
        base = self.variant_prefix(cat, iid, body.get("base_heal") or [])
        lin = np.load(base + "_preview.npy").astype(np.float32)
        H, W = lin.shape[:2]
        box = engine.gen_box(stroke, H, W)
        photo, mask, scale = engine.gen_inputs(lin, stroke, box)
        text = gemini.fill_prompt(prompt)
        results, errors = [None] * n, []

        def one(i):
            try:
                if provider == "flux":
                    results[i] = flux.fill(key, prompt, photo, mask)
                else:
                    results[i] = gemini.edit_image(key, model, text, [photo, mask])
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))
        threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=240)
        cands = []
        for data in results:
            if not data:
                continue
            try:
                im = Image.open(io.BytesIO(data)).convert("RGB")
            except Exception:
                errors.append("Gemini returned an unreadable image")
                continue
            if im.size != (engine.GEN_SIZE, engine.GEN_SIZE):
                im = im.resize((engine.GEN_SIZE, engine.GEN_SIZE), Image.LANCZOS)
            path = os.path.join(GEN_DIR, f"{iid}_{uuid.uuid4().hex[:12]}.png")
            im.save(path, "PNG")
            th = io.BytesIO(); im.resize((240, 240), Image.LANCZOS).save(th, "JPEG", quality=85)
            cands.append({"asset": path, "thumb": "data:image/jpeg;base64," + base64.b64encode(th.getvalue()).decode()})
        if not cands:
            raise ValueError(errors[0] if errors else "Gemini didn't return an image.")
        entry = {"type": "gen", "pts": stroke["pts"], "r": stroke["r"], "prompt": prompt, "box": box,
                 "scale": scale, "model": model}
        return {"entry": entry, "candidates": cands, "errors": errors[:3]}

    def _cat(self) -> Catalog:
        if not self.catalog:
            raise ValueError("No folder open")
        return self.catalog

    # -- accurate preview ---------------------------------------------------------
    def accurate(self, body: dict) -> bytes | None:
        cat = self._cat()
        iid = body["id"]
        im = cat.images[iid]
        long_edge = int(min(max(int(body.get("long_edge", 1400)), 256), engine.PREVIEW_LONG))
        src = self.source_prefix(cat, iid, body.get("settings") or im["settings"])   # may take a few seconds
        with self.accurate_lock:
            prev = self.accurate_tokens.get(iid)
            token = (prev[0] + 1) if prev else 1
            if prev:
                prev[1].cancel()
            # cancel queued renders of other images too - the user moved on
            for other, (_, f) in list(self.accurate_tokens.items()):
                if other != iid:
                    f.cancel()
            args = (workers.accurate_preview, src + "_preview.npy", body.get("settings") or im["settings"], im.get("auto_ev", 0.0), long_edge)
            try:
                fut = self.preview_pool.submit(*args)
            except cf.process.BrokenProcessPool:  # a worker crashed (e.g. out of memory): start fresh
                self.preview_pool = make_pool(2)
                fut = self.preview_pool.submit(*args)
            self.accurate_tokens[iid] = (token, fut)
        try:
            data = fut.result(timeout=180)
        except cf.CancelledError:
            return None
        with self.accurate_lock:
            cur = self.accurate_tokens.get(iid)
            if cur and cur[0] != token:
                return None
        return data

    # -- export ------------------------------------------------------------------
    @staticmethod
    def _export_paths(cat: Catalog, ids: list[str], out_dir: str, suffix: str, ext: str) -> dict[str, str]:
        """Where each photo is saved. Photos that share a name (a.jpg and a.png) get different ones, the same every
        time. In a folder of photos nothing that is already there is replaced: it could be an original."""
        stems = {iid: os.path.splitext(cat.images[iid]["name"])[0] for iid in cat.order}
        used, names = {s.lower() for s in stems.values()}, {}
        first = set()
        for iid, stem in stems.items():
            name, n = stem, 0
            if stem.lower() in first:
                while name.lower() in used:
                    n += 1
                    name = f"{stem}-{n}"
            first.add(stem.lower())
            used.add(name.lower())
            names[iid] = name
        photos = {os.path.realpath(os.path.dirname(os.path.join(cat.folder, im["name"]))) for im in cat.images.values()}
        opened = os.path.exists(os.path.join(APP_DIR, "catalogs", _sha(os.path.abspath(out_dir)) + ".json"))
        out, taken = {}, set()
        for iid in ids:
            path, n = os.path.join(out_dir, f"{names[iid]}{suffix}{ext}"), 0
            keep = opened or os.path.realpath(os.path.dirname(path)) in photos
            while keep and (os.path.exists(path) or path.lower() in taken):
                n += 1
                path = os.path.join(out_dir, f"{names[iid]}{suffix}-{n}{ext}")
            taken.add(path.lower())
            out[iid] = path
        return out

    def export(self, body: dict) -> dict:
        cat = self._cat()
        ids = [i for i in body.get("ids", []) if i in cat.images and cat.images[i]["status"] == "ready"]
        if not ids:
            raise ValueError("Nothing to export")
        fmt = body.get("format", "jpg")
        ext = {"jpg": ".jpg", "tif16": ".tif", "tif8": ".tif", "png": ".png"}[fmt]
        out_dir = os.path.expanduser(body.get("out_dir") or exports_folder(cat.folder))
        opts = {"mode": body.get("mode", "full"), "format": fmt, "quality": int(body.get("quality", 92)),
                "long_edge": int(body["long_edge"]) if body.get("long_edge") else None}
        paths = self._export_paths(cat, ids, out_dir, body.get("suffix") or "", ext)
        jid = _sha(f"{time.time()}{ids}", 8)
        job = {"id": jid, "total": len(ids), "done": 0, "failed": 0, "items": {}, "out_dir": out_dir,
               "started": time.time(), "mode": opts["mode"], "finished": None, "cancelled": False}
        for iid in ids:
            im = cat.images[iid]
            job["items"][iid] = {"name": im["name"], "status": "queued"}
            self.exports.add(job, iid, os.path.join(cat.folder, im["name"]), copy.deepcopy(im["settings"]),
                             im.get("auto_ev", 0.0), paths[iid], opts)
        with self.jobs_lock:
            self.jobs[jid] = job
        self.exports.pump()
        self.prefs.data["last_export"] = {k: body.get(k) for k in ("mode", "format", "quality", "long_edge",
                                                                    "out_dir", "suffix")}
        self.prefs.save()
        self.bump_jobs()
        return {"job": jid}

    def cancel_job(self, jid: str):
        job = self.jobs.get(jid)
        if job:
            job["cancelled"] = True
            self.exports.cancel(job)
        self.bump_jobs()

    def jobs_public(self):
        with self.jobs_lock:
            out = []
            for j in self.jobs.values():
                d = {k: v for k, v in j.items() if not k.startswith("_")}
                d["running"] = sum(1 for it in j["items"].values() if it["status"] == "running")
                out.append(d)
            return sorted(out, key=lambda j: -j["started"])

    def set_export_workers(self, n: int | None):
        self.prefs.data["export_cores"] = max(1, min(max_export_workers(), int(n))) if n else None
        self.prefs.save()
        self.exports.resize_pool()


EXPORT_TMP = os.path.join(CACHE_ROOT, "export-tmp")


class Exporter:
    """Runs export jobs so that every export process has work, and one photo can use all of them.

    A large full-simulation photo is split into tiles (see workers.export_prepare). Tasks go to the
    pool only while a process is free and there is free memory for them, so a batch keeps the cores
    busy without making the Mac swap, and photos already started are finished before new ones begin.
    """

    def __init__(self, app: "App"):
        self.app = app
        self.lock = threading.RLock()
        self.waiting: list[dict] = []     # photos not started yet
        self.outstanding = 0              # tasks submitted to the pool and not finished
        self.tasks: dict[int, dict] = {}  # photos in progress, by id
        self.resize_later = False
        self.recheck: threading.Timer | None = None
        self.recent: list[float] = []     # when recent tasks started (their memory may not show yet)
        shutil.rmtree(EXPORT_TMP, ignore_errors=True)   # left over from a crash or force-quit

    def resize_pool(self):
        """Match the pool to the setting. While exports run, the new limit already applies to new tasks,
        and the pool itself is replaced once they finish, so memory never holds two pools' worth of work."""
        with self.lock:
            if self.outstanding:
                self.resize_later = True
                return
            self.resize_later = False
            old = self.app.export_pool
            self.app.export_pool = make_pool(export_workers(self.app.prefs))
        old.shutdown(wait=False, cancel_futures=False)

    def add(self, job, iid, src, settings, auto_ev, out_path, opts):
        with self.lock:
            self.waiting.append({"job": job, "iid": iid, "args": (src, settings, auto_ev, out_path, opts),
                                 "futs": set(), "queue": [], "tmp": None, "left": 0})

    def _can_start(self) -> bool:
        if self.outstanding >= export_workers(self.app.prefs):
            return False
        if not self.outstanding:
            return True
        now = time.time()
        self.recent = [r for r in self.recent if now - r < 3]   # a task has most of its memory after a few seconds
        free = free_memory_gb()
        return free is None or free - 2.5 * len(self.recent) >= 3.0

    def pump(self):
        with self.lock:
            for t in sorted(self.tasks.values(), key=lambda t: t["started"]):   # photos in progress first
                while t["queue"] and self._can_start():
                    self._submit(t, *t["queue"].pop(0))
            while self.waiting and self._can_start():
                t = self.waiting.pop(0)
                if t["job"]["cancelled"]:
                    self._end(t, cancelled=True)
                    continue
                self.tasks[id(t)] = t
                t["started"] = time.time()
                t["job"]["items"][t["iid"]]["status"] = "running"
                if t["args"][4]["mode"] != "fast":
                    t["tmp"] = os.path.join(EXPORT_TMP, _sha(f"{t['args'][3]}{time.time()}"))
                self._submit(t, self._prepared, workers.export_prepare, *t["args"], t["tmp"])
            # held back for memory: look again shortly, not only when a task finishes
            more = self.waiting or any(t["queue"] for t in self.tasks.values())
            if more and self.outstanding < export_workers(self.app.prefs) and not self.recheck:
                self.recheck = threading.Timer(2.0, self._recheck)
                self.recheck.daemon = True
                self.recheck.start()
        self.app.bump_jobs()

    def _recheck(self):
        with self.lock:
            self.recheck = None
        self.pump()

    def cancel(self, job):
        with self.lock:
            for t in [t for t in self.waiting if t["job"] is job]:
                self.waiting.remove(t)
                self._end(t, cancelled=True)
            pending = [f for t in list(self.tasks.values()) if t["job"] is job for f in list(t["futs"])]
        for f in pending:
            f.cancel()   # runs the done callback, which ends the photo
        with self.lock:   # photos whose tasks are all running end when those finish; say so now
            for t in [t for t in self.tasks.values() if t["job"] is job]:
                self._end(t, cancelled=True)

    def _submit(self, t, then, fn, *args):
        with self.lock:
            try:
                fut = self.app.export_pool.submit(fn, *args)
            except (cf.process.BrokenProcessPool, RuntimeError):   # a process crashed (e.g. out of memory)
                self.app.export_pool = make_pool(export_workers(self.app.prefs))
                fut = self.app.export_pool.submit(fn, *args)
            self.outstanding += 1
            self.recent.append(time.time())
            t["futs"].add(fut)
        fut.add_done_callback(lambda f: self._done(t, f, then))

    def _done(self, t, f, then):
        with self.lock:
            self.outstanding -= 1
            t["futs"].discard(f)
            if id(t) in self.tasks:
                try:
                    if t["job"]["cancelled"] or f.cancelled():
                        raise cf.CancelledError()
                    then(t, f.result())
                except cf.CancelledError:
                    self._end(t, cancelled=True)
                except Exception as e:  # noqa: BLE001
                    self._end(t, error=f"{type(e).__name__}: {e}")
            if self.resize_later and not self.outstanding:
                threading.Thread(target=self.resize_pool, daemon=True).start()
        self.pump()

    def _prepared(self, t, r):
        if "done" in r:
            return self._end(t, result=r["done"])
        settings = t["args"][1]
        t["left"] = len(r["tiles"])
        it = t["job"]["items"][t["iid"]]
        it.update(tiles=t["left"], tiles_done=0)
        t["queue"] = [(self._tiled, workers.export_tile, t["tmp"], settings, r["plan"], ty, tx) for ty, tx in r["tiles"]]

    def _tiled(self, t, _r):
        t["left"] -= 1
        it = t["job"]["items"][t["iid"]]
        it["tiles_done"] = it.get("tiles_done", 0) + 1
        if t["left"] == 0:
            _, settings, _, out_path, opts = t["args"]
            self._submit(t, lambda t, r: self._end(t, result=r), workers.export_finish, t["tmp"], settings,
                         out_path, opts)
        else:
            self.app.bump_jobs()

    def _end(self, t, *, result=None, error=None, cancelled=False):
        """Record how the photo ended (once), cancel its other tasks and remove its temporary files."""
        job, it = t["job"], t["job"]["items"][t["iid"]]
        if id(t) not in self.tasks and it["status"] != "queued":
            return
        self.tasks.pop(id(t), None)
        t["queue"] = []
        for f in list(t["futs"]):
            f.cancel()
        if t["tmp"]:
            threading.Thread(target=shutil.rmtree, args=(t["tmp"], True), daemon=True).start()
        if result is not None:
            it.update(status="done", seconds=round(time.time() - t["started"], 1), **result)
            job["done"] += 1
        elif cancelled:
            it["status"] = "cancelled"
            job["failed"] += 1
        else:
            it.update(status="error", error=error)
            report.note("Export failed", error)
            job["failed"] += 1
        if job["done"] + job["failed"] >= job["total"]:
            job["finished"] = time.time()
        self.app.bump_jobs()


APPSTATE: App | None = None


# --------------------------------------------------------------------------
# HTTP

def _lut_bytes(lut: np.ndarray) -> bytes:
    # WebGL 3D texture order: x (r) fastest, then y (g), then z (b)
    return np.ascontiguousarray(np.transpose(lut, (2, 1, 0, 3))).astype(np.float16).tobytes()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "SpektraGalleryAI/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    # helpers
    def _send(self, code, body: bytes, ctype="application/json", headers=None, cache=False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=86400" if cache else "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200, noted=False):
        if code == 400 and not noted:   # for bug reports; exceptions are in the log already
            report.note(f"{self.path} refused", obj.get("error"))
        self._send(code, json.dumps(obj).encode())

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _file(self, path, ctype):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            return self._send(404, b"not found", "text/plain")
        self._send(200, data, ctype)

    def _from_app(self) -> bool:
        """Only the app's own page may use this server. Websites open in a browser can reach it too, and must not
        be able to read or change anything."""
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        ok = host.rsplit(":", 1)[0] in ("127.0.0.1", "localhost") and origin in (None, f"http://{host}")
        if not ok:
            self.close_connection = True
            self._json({"error": "not allowed"}, 403)
        return ok

    def do_GET(self):
        try:
            if self._from_app():
                self._get()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._json({"error": str(e)}, 500, noted=True)

    def do_POST(self):
        try:
            if self._from_app():
                self._post()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._json({"error": str(e)}, 400, noted=True)

    def _get(self):
        app = APPSTATE
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, urllib.parse.parse_qs(u.query)
        if path in ("/", "/index.html"):
            return self._file(os.path.join(STATIC, "index.html"), "text/html; charset=utf-8")
        if path.startswith("/static/"):
            name = os.path.normpath(path[len("/static/"):].lstrip("/"))
            if name.startswith(".."):
                return self._send(403, b"", "text/plain")
            ctype = {"js": "text/javascript", "css": "text/css", "svg": "image/svg+xml",
                     "png": "image/png"}.get(name.rsplit(".", 1)[-1], "application/octet-stream")
            return self._file(os.path.join(STATIC, name), ctype + ("; charset=utf-8" if "text" in ctype else ""))
        if path == "/api/init":
            cat = app.catalog
            updater.mark_started(HERE)   # the engine and page loaded: this version works
            return self._json({
                "stocks": engine.list_stocks(), "defaults": engine.DEFAULTS, "groups": engine.GROUPS,
                "lut_keys": engine.LUT_KEYS, "adv_schema": engine.adv_schema(), "formats": {k: v[0] for k, v in engine.FILM_FORMATS.items()},
                "consts": {"LUT_N": engine.LUT_N, "EV_LO": engine.EV_LO, "EV_SPAN": engine.EV_SPAN},
                "recent": app.prefs.data.get("recent", []), "presets": app.prefs.data.get("presets", []),
                "last_export": app.prefs.data.get("last_export", {}),
                "export_cores": app.prefs.data.get("export_cores"),   # None: automatic
                "max_export_workers": max_export_workers(),
                "catalog": self._catalog_payload(cat) if cat else None,
                "seq": app.seq, "version": UPDATER.current,
                "feedback": {"max": feedback.MAX_MESSAGE} if feedback.available() else None,
                "tour_seen": int(app.prefs.data.get("tour_seen", 0)),   # newest tour version seen, 0 = none
            })
        if path == "/api/poll":
            since = int(qs.get("since", ["0"])[0])
            with app.cond:
                if app.seq <= since:
                    app.cond.wait(timeout=20)
                seq = app.seq
                ids = [i for i, s in app.changed.items() if s > since]
            cat = app.catalog
            imgs = [cat.public(i) for i in ids if cat and i in cat.images]
            return self._json({"seq": seq, "images": imgs, "jobs": app.jobs_public(),
                               "folder": cat.folder if cat else None})
        if path == "/api/cull/sources":
            return self._json({"cards": cull.memory_cards(),
                               "recent": [p for p in app.prefs.data.get("cull_recent", []) if os.path.isdir(p)],
                               "open": app.cull.root if app.cull and not app.cull.closed else None,
                               "last": app.prefs.data.get("cull_import", {}), "home": os.path.expanduser("~")})
        if path == "/api/cull/poll":
            r = app.cull_session().poll(int(qs.get("since", ["0"])[0]))
            r["import"] = app.cull_import.status() if app.cull_import else None
            return self._json(r)
        if path.startswith("/api/cull/image/"):     # /api/cull/image/<thumb|view|full|face number>/<photo>
            kind, iid = path.split("/")[4:6]
            s = app.cull_session()
            if iid not in s.items or not (kind in ("thumb", "view", "full") or kind.isdigit()):
                return self._send(404, b"", "text/plain")
            if kind in ("view", "full") and not s.wait_for(iid, kind):
                return self._send(404, b"", "text/plain")
            end = {"thumb": "_t", "view": "_v", "full": "_x"}.get(kind, f"_f{kind}")
            with open(s.prefix(iid) + end + ".jpg", "rb") as f:
                return self._send(200, f.read(), "image/jpeg", cache=True)
        if path == "/api/cache":
            return self._json(CACHE.usage(app.cache_dir))
        if path == "/api/adv-defaults":
            film, prt = qs.get("film", [""])[0], qs.get("print", [""])[0]
            return self._json(engine.adv_defaults(film, prt))
        if path.startswith("/api/thumb/"):
            iid = path.rsplit("/", 1)[-1]
            cat = app._cat()
            p = cat.prefix(iid) + "_thumb.jpg"
            try:
                with open(p, "rb") as f:
                    data = f.read()
            except FileNotFoundError:
                return self._send(404, b"", "text/plain")
            return self._send(200, data, "image/jpeg", {"Cache-Control": "max-age=31536000"})
        if path.startswith("/api/preview/") or path.startswith("/api/halo/"):
            kind = "preview" if path.startswith("/api/preview/") else "halo"
            iid = path.rsplit("/", 1)[-1]
            cat = app._cat()
            pre = cat.prefix(iid)
            for k in "hn":      # variants: removals, then noise reduction
                v = qs.get(k, [""])[0]
                if v and all(c in "0123456789abcdef" for c in v):
                    pre += f"_{k}{v}"
            if not os.path.exists(pre + f"_{kind}.npy"):
                return self._json({"error": "removal not built yet"}, 409)
            arr = np.load(pre + f"_{kind}.npy")
            return self._send(200, np.ascontiguousarray(arr, dtype=np.float16).tobytes(), "application/octet-stream",
                              {"X-W": arr.shape[1], "X-H": arr.shape[0]})
        return self._send(404, b"not found", "text/plain")

    def _catalog_payload(self, cat: Catalog):
        return {"folder": cat.folder, "exports": exports_folder(cat.folder), "images": [cat.public(i) for i in cat.order], "chosen": cat.include is not None}

    def _post(self):
        app = APPSTATE
        path = urllib.parse.urlparse(self.path).path
        body = self._body()
        if path == "/api/pick-folder":
            return self._json({"path": pick_folder()})
        if path == "/api/cull/open":
            s = app.cull_open(body["path"])
            return self._json({"id": s.id, "root": s.root})
        if path == "/api/cull/want":
            app.cull_session().set_want(body.get("ids", []))
            return self._json({"ok": True})
        if path == "/api/cull/mark":
            app.cull_session().mark(body.get("marks", {}))
            return self._json({"ok": True})
        if path == "/api/cull/import":
            return self._json(app.cull_do_import(body))
        if path == "/api/cull/import/cancel":
            if app.cull_import:
                app.cull_import.cancelled = True
            return self._json({"ok": True})
        if path == "/api/catalog":      # the folder the app has open now (an import opens one by itself)
            return self._json({"catalog": self._catalog_payload(app._cat()), "recent": app.prefs.data["recent"]})
        if path == "/api/open":
            if body.get("ask") and (wait := app.unprepared(body["path"])):
                return self._json({"ask": wait})
            cat = app.open_folder(body["path"], everything=bool(body.get("everything")))
            return self._json({"catalog": self._catalog_payload(cat), "recent": app.prefs.data["recent"],
                               "seq": app.seq})
        if path == "/api/cache/clear":
            return self._json({"freed": CACHE.clear(app.cache_dir), **CACHE.usage(app.cache_dir)})
        if path == "/api/update/check":
            try:
                st = UPDATER.check(bool(body.get("force")))
                return self._json({**st, "prompt": UPDATER.prompt(app.prefs.data.get("update_later", {}))})
            except Exception as e:  # noqa: BLE001  (offline, or nothing published yet)
                return self._json({**UPDATER.status(), "error": str(e)})
        if path == "/api/update/later":   # the update window was closed without installing
            app.prefs.data["update_later"] = {"version": str(body["version"]), "at": time.time()}
            app.prefs.save()
            return self._json({"ok": True})
        if path == "/api/update/install":
            try:
                return self._json(UPDATER.install())
            except Exception as e:  # noqa: BLE001
                return self._json({"error": str(e)}, 400)
        if path == "/api/update/restart":
            if any(not j["finished"] for j in app.jobs_public()):
                return self._json({"error": "Exports are still running. Restart when they finish."}, 400)
            if app.cull_import and not app.cull_import.finished:
                return self._json({"error": "Photos are still being copied. Restart when that finishes."}, 400)
            restart_app(app)
            return self._json({"ok": True})
        if path == "/api/report":         # what a bug report would send, to be shown first
            return self._json(report.build(UPDATER.current, body, app, engine.DEFAULTS))
        if path == "/api/page-error":     # something went wrong in the window itself
            report.note("Window error", body.get("message", ""))
            return self._json({"ok": True})
        if path == "/api/feedback":
            try:
                if body.get("browser"):   # sending failed: open the form's own page, filled in
                    webbrowser.open(feedback.form_link(body, UPDATER.current))
                else:
                    feedback.send(body, UPDATER.current)
                return self._json({"ok": True})
            except feedback.FeedbackError as e:
                return self._json({"error": str(e)}, 400)
        if path == "/api/rescan":
            cat = app._cat()
            return self._json({"catalog": self._catalog_payload(app.open_folder(cat.folder))})
        if path == "/api/gen/status":
            return self._json(app.gen_status())
        if path == "/api/gen/key":
            if body.get("delete"):
                gemini.delete_key()
                return self._json(app.gen_status())
            try:
                return self._json(app.gen_set_key(str(body.get("key", ""))))
            except gemini.GeminiError as e:
                return self._json({"error": str(e)}, 400)
        if path == "/api/gen/flux-credits":
            key = flux.get_key()
            if not key:
                return self._json({"credits": None})
            try:
                return self._json({"credits": flux.check_key(key)})
            except flux.FluxError as e:
                return self._json({"credits": None, "error": str(e)})
        if path == "/api/gen/flux-key":
            if body.get("delete"):
                flux.delete_key()
                return self._json(app.gen_status())
            try:
                return self._json(app.gen_set_flux_key(str(body.get("key", ""))))
            except flux.FluxError as e:
                return self._json({"error": str(e)}, 400)
        if path == "/api/gen/settings":
            if body.get("model"):
                app.prefs.data["gemini_model"] = str(body["model"])[:80]
            if body.get("variations"):
                app.prefs.data["gemini_variations"] = max(1, min(4, int(body["variations"])))
            if body.get("provider") in ("gemini", "flux"):
                app.prefs.data["gen_provider"] = body["provider"]
            app.prefs.save()
            return self._json(app.gen_status())
        if path == "/api/genfill":
            try:
                return self._json(app.genfill(body))
            except (gemini.GeminiError, flux.FluxError, ValueError) as e:
                return self._json({"error": str(e)}, 400)
        if path == "/api/open-url":
            if body.get("url") in ("https://aistudio.google.com/apikey", "https://aistudio.google.com/usage",
                                   "https://dashboard.bfl.ai", "https://bfl.ai/pricing",
                                   "https://ai.google.dev/gemini-api/docs/pricing"):
                subprocess.run(["open", body["url"]])
            return self._json({"ok": True})
        if path == "/api/heal":
            cat = app._cat()
            t = time.time()
            heal = engine._clean_heal(body.get("heal"))
            nr = denoise.params(body.get("nr"))
            app.source_prefix(cat, body["id"], {**nr, "heal": heal})
            return self._json({"h": engine.heal_hash(heal) if heal else "", "n": denoise.key(nr), "ms": int((time.time() - t) * 1000)})
        if path == "/api/noise":
            return self._json(app.noise_view(body))
        if path == "/api/lut":
            s = engine.normalize_settings(body.get("settings"))
            t = time.time()
            with contextlib.redirect_stdout(io.StringIO()):
                key, lut = engine.bake_lut(s)
            return self._send(200, _lut_bytes(lut), "application/octet-stream",
                              {"X-N": engine.LUT_N, "X-Key": key, "X-Ms": int((time.time() - t) * 1000)})
        if path == "/api/settings":
            return self._json(app.update_settings(body))
        if path == "/api/meta":
            return self._json(app.update_meta(body))
        if path == "/api/autowb":
            # per-photo auto white balance, measured on the cached linear thumbnail
            cat = app._cat()
            out = {}
            for iid in list(body.get("ids") or [])[:10000]:
                pth = cat.prefix(iid) + "_thumb.npy"
                if iid not in cat.images or not os.path.exists(pth):
                    continue
                try:
                    temp, tint = engine.auto_white_balance(np.load(pth))
                except Exception:  # noqa: BLE001
                    continue
                out[iid] = {"temp": temp, "tint": tint}
            return self._json({"wb": out})
        if path == "/api/accurate":
            data = app.accurate(body)
            if data is None:
                return self._send(204, b"", "text/plain")
            return self._send(200, data, "image/jpeg")
        if path == "/api/export":
            return self._json(app.export(body))
        if path == "/api/export/cancel":
            app.cancel_job(body["job"])
            return self._json({"ok": True})
        if path == "/api/export/workers":
            app.set_export_workers(body["n"])
            return self._json({"ok": True})
        if path == "/api/presets":
            app.prefs.data["presets"] = body.get("presets", [])
            app.prefs.save()
            return self._json({"ok": True})
        if path == "/api/tour":   # the first-launch tour was finished or skipped
            app.prefs.data["tour_seen"] = max(int(app.prefs.data.get("tour_seen", 0)), int(body.get("version", 1)))
            app.prefs.save()
            return self._json({"ok": True})
        if path == "/api/reveal":
            p = body.get("path")
            if p and os.path.exists(p):
                subprocess.run(["open", "-R", p] if os.path.isfile(p) else ["open", p])
            return self._json({"ok": True})
        return self._send(404, b"not found", "text/plain")


# --------------------------------------------------------------------------
# native window (pywebview / WKWebView)

WINDOW = None
ICON = os.path.join(HERE, "static", "AppIcon.icns")


def pick_folder() -> str | None:
    if WINDOW is not None:
        import webview
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG
        r = WINDOW.create_file_dialog(kind)
        return (r[0] if isinstance(r, (list, tuple)) else r) if r else None
    script = 'POSIX path of (choose folder with prompt "Choose a folder of photos")'
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def _patch_cocoa_keys():
    """pywebview swallows ⌘V/⌘A/⌘Z before the page sees them; let the page handle them.

    Text fields still get copy/paste/select-all through the Edit menu when the page doesn't
    claim the shortcut. Only ⌘Q and ⌘W stay native.
    """
    try:
        import AppKit
        import objc
        from webview.platforms.cocoa import BrowserView
        host = BrowserView.WebKitHost

        def keyDown_(self, event):
            if event.modifierFlags() & AppKit.NSCommandKeyMask:
                ch = event.charactersIgnoringModifiers()
                if ch == "q":
                    BrowserView.app.terminate_(self)
                    return
                if ch == "w":
                    self.window().performClose_(event)
                    return
            objc.super(host, self).keyDown_(event)

        objc.classAddMethods(host, [objc.selector(keyDown_, selector=b"keyDown:", signature=b"v@:@")])
    except Exception:
        traceback.print_exc()


def _set_app_identity():
    """Show the app's name (not "Python") in the menu bar and Dock."""
    try:
        from Foundation import NSBundle
        info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
        info["CFBundleName"] = APP_NAME
        info["CFBundleDisplayName"] = APP_NAME
    except Exception:
        pass


def _set_dock_icon():
    try:
        import AppKit
        from PyObjCTools import AppHelper

        def go():
            img = AppKit.NSImage.alloc().initWithContentsOfFile_(ICON)
            if img:
                AppKit.NSApplication.sharedApplication().setApplicationIconImage_(img)
        AppHelper.callAfter(go)
    except Exception:
        pass


def run_window(url: str, app: "App | None", on_ready=None):
    global WINDOW
    import webview
    _set_app_identity()
    _patch_cocoa_keys()
    win = webview.create_window(APP_NAME, url, width=1480, height=940, min_size=(1000, 640),
                                background_color="#161718", text_select=True)
    WINDOW = win
    state = {"warned": 0.0}

    def on_closing():
        copying = app is not None and app.cull_import is not None and not app.cull_import.finished
        busy = copying or (app is not None and any(not j["finished"] for j in app.jobs_public()))
        if busy and time.time() - state["warned"] > 8:
            state["warned"] = time.time()
            threading.Thread(target=lambda: win.evaluate_js(
                "toast('Photos are still being copied — close the window again to quit and stop' , 6000)" if copying else
                "toast('Exports are still running — close the window again to quit and cancel them', 6000)"),
                daemon=True).start()
            return False
        return True

    win.events.closing += on_closing

    def started():
        _set_dock_icon()
        if on_ready:
            on_ready(win)

    os.makedirs(os.path.join(APP_DIR, "webview"), exist_ok=True)
    webview.start(started, private_mode=False, storage_path=os.path.join(APP_DIR, "webview"))


def _shutdown(app: "App | None"):
    if app is None:
        return
    try:
        if app.catalog:
            app.catalog.save(force=True)
    except Exception:
        traceback.print_exc()
    if app.cull:
        app.cull.close()
    for pool in [app.preview_pool, app.export_pool, app.import_pool]:
        if pool is None:
            continue
        for p in list((getattr(pool, "_processes", None) or {}).values()):
            try:
                p.terminate()
            except Exception:
                pass


def main():
    global APPSTATE
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--port", type=int, default=8775)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--window", action="store_true", help="open in a native app window instead of the browser")
    args = ap.parse_args()
    report.start_log()
    import socket
    import urllib.request
    port = args.port
    for port in range(args.port, args.port + 20):
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                break  # free
        try:  # something is listening: is it already this app?
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/init", timeout=3) as r:
                if r.headers.get("Server", "").startswith("SpektraGalleryAI"):
                    url = f"http://127.0.0.1:{port}/"
                    print(f"{APP_NAME} is already running at {url} - opening it.", flush=True)
                    if args.folder:
                        urllib.request.urlopen(urllib.request.Request(
                            url + "api/open", data=json.dumps({"path": args.folder}).encode(),
                            headers={"Content-Type": "application/json"}), timeout=30).read()
                    if args.window:
                        run_window(url, None)
                    elif not args.no_browser:
                        webbrowser.open(url)
                    return
        except Exception:
            pass
    else:
        sys.exit("No free port found for Foxden.")
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    print("Loading film engine…", flush=True)
    import spektrafilm  # noqa: F401  - import once here; concurrent first imports from threads can deadlock
    engine.list_stocks()
    APPSTATE = App()
    folder = args.folder
    if not folder:  # reopen the last folder, like Lightroom reopens its catalog
        folder = next((f for f in APPSTATE.prefs.data.get("recent", []) if os.path.isdir(f)), None)
    if folder:
        try:
            APPSTATE.open_folder(folder)
        except Exception:
            traceback.print_exc()
    url = f"http://127.0.0.1:{port}/"
    print(f"{APP_NAME} running at {url}  (Ctrl+C to quit)", flush=True)
    if args.window:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            run_window(url, APPSTATE)
        finally:
            _shutdown(APPSTATE)
            os._exit(0)
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if APPSTATE.catalog:
            APPSTATE.catalog.save(force=True)


if __name__ == "__main__":
    mp.freeze_support()
    main()
