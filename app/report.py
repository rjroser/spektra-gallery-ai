"""Bug reports: a short text that says what went wrong, readable by a person and by Claude.

Everything the app prints goes to one log file, so a report also covers a crash that happened before the app was
opened again. ``build`` turns the end of that log into a summary, the errors (repeated ones counted, each with a code
that is the same in everyone's reports), the open photo's settings and the last lines of the log.

A report never holds photo names, folders, the user's name, keys or prompts: ``hide`` takes them out. When in doubt it
hides too much. The person sees the exact text before sending it.
"""
from __future__ import annotations

import collections
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import zlib

LOG = os.environ.get("SPEKTRA_LOG") or os.path.expanduser("~/Library/Logs/SpektraGalleryAI.log")
MAX_REPORT = 12_000   # characters; a spreadsheet cell holds 50,000
STARTED = time.time()

EXT = ("nef|nrw|cr2|cr3|crw|arw|sr2|srf|raf|dng|orf|rw2|pef|srw|x3f|3fr|fff|iiq|rwl|raw|jpe?g|tiff?|png|hei[cf]|hif|"
       "exr|webp|psd|xmp|mov|mp4|npy")


# ---- writing the log ---------------------------------------------------------------------------------
class _Timed:
    """Adds the time to the log, on a line of its own, whenever something is printed after a pause."""
    lock = threading.Lock()
    last = 0.0
    line_start = True

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        with _Timed.lock:
            now = time.time()
            if text and _Timed.line_start and now - _Timed.last >= 1:
                self._stream.write(time.strftime("-- %Y-%m-%d %H:%M:%S\n", time.localtime(now)))
                _Timed.last = now
            if text:
                _Timed.line_start = text.endswith("\n")
            return self._stream.write(text)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def start_log() -> None:
    import faulthandler
    try:
        faulthandler.enable(sys.__stderr__)   # a hard crash leaves its Python stack in the log too
    except (OSError, ValueError, AttributeError):
        pass
    sys.stdout, sys.stderr = _Timed(sys.stdout), _Timed(sys.stderr)


def note(what: str, message) -> None:
    """Put a problem that isn't a Python exception in the log, on one line."""
    try:
        print(f"! {what}: {' | '.join(str(message).split(chr(10)))[:1500]}", flush=True)
    except Exception:  # noqa: BLE001  (the disk is full: nothing useful can be done here)
        pass


# ---- hiding private things ---------------------------------------------------------------------------
# the app's own code and libraries: shortened, not hidden
_CODE = [(re.compile(r"/[^\"'\n]*?/(?:Contents/Resources/app|updates/[\d.]+/app)/"), "app/"),
         (re.compile(r"/[^\"'\n]*/site-packages/"), "lib/"),
         (re.compile(r"/[^\"'\n]*/lib/python3\.\d+/"), "python/"),
         (re.compile(re.escape(os.path.dirname(os.path.abspath(__file__)) + os.sep)), "app/"),
         (re.compile(r"http://(?:127\.0\.0\.1|localhost):\d+/"), "")]
_KEYED = re.compile(r"(?i)\b((?:api[_-]?|x-)?key|token|authorization|bearer)(\"?\s*[=:]\s*\"?)[^\s\"',&]+")
_KEYS = re.compile(r"AIza[\w-]{10,}|\bbfl_\w+|\b(?=[\w-]*\d)[A-Za-z0-9_-]{32,}\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_FILE = re.compile(rf"(?:[^\"':‹›|\n]|'(?=\w))*\.({EXT})\b", re.I)

_NAMED = re.compile(rf"^(Cull: |! Photo not prepared: ).*\.({EXT})\b", re.I)   # lines that start with a file's name


def _hide_paths(line: str, roots: re.Pattern) -> str:
    """A path runs to its closing quote. A quote may also be part of a name (Jo's), so only one that looks like the
    end counts, and without quotes the path runs to the end of the line."""
    out = ""
    while m := roots.search(line):
        quote = line[m.start() - 1] if m.start() and line[m.start() - 1] in "\"'" else ""
        end = re.compile(quote + r"(?=\.?$|[,;:)\]]| ->)").search(line, m.end()) if quote else None
        stop = end.start() if end else len(line)
        ext = re.findall(rf"\.({EXT})\b", line[m.start():stop], re.I)
        out += line[:m.start()] + f"‹path{', ' + ext[-1].lower() if ext else ''}›"
        line = line[stop:]
    return out + line


def hide(text: str, folders=(), names=()) -> str:
    """Take out paths, file names, the user's name, keys and email addresses."""
    home = os.path.expanduser("~")
    user = os.path.basename(home)
    roots = re.compile("|".join(re.escape(r) for r in sorted(
        {"/Users/", "/Volumes/", "/private/", "/var/folders/", "~/", home, *(f for f in folders if f and len(f) > 1)},
        key=len, reverse=True)))
    names = sorted({n for n in names if len(n) > 4 and "." in n}, key=len, reverse=True)
    known = re.compile("|".join(map(re.escape, names))) if names else None
    lines, code = [], False
    for line in text.split("\n"):
        for rx, to in _CODE:
            line = rx.sub(to, line)
        ours = re.match(r'\s+File "(app|lib|python)/', line)
        if not (code and line.startswith("    ")) and not ours:   # lines of the app's own code hold nothing private
            line = _hide_paths(line, roots)
            if known:
                line = known.sub(lambda m: f"‹file, {m[0].rsplit('.', 1)[1].lower()}›", line)
            line = _NAMED.sub(lambda m: f"{m[1]}‹file, {m[2].lower()}›", line)
            line = _FILE.sub(lambda m: re.match(r"\s*", m[0])[0] + f"‹file, {m[1].lower()}›", line)
            line = _KEYED.sub(r"\1\2‹hidden›", line)
            line = _KEYS.sub("‹hidden›", line)
            line = _EMAIL.sub("‹email›", line)
            if len(user) > 2:
                line = re.sub(rf"(?i)(?<![A-Za-z]){re.escape(user)}(?![A-Za-z])", "‹user›", line)
            code = False
        else:
            code = True
        lines.append(line)
    return "\n".join(lines)


# ---- reading the log ---------------------------------------------------------------------------------
_CHAIN = ("The above exception", "During handling of the above")


def _code(*parts) -> str:
    return f"{zlib.crc32('|'.join(parts).encode()) & 0xffff:04X}"


def problems(log: str) -> list[dict]:
    """The errors in the log, oldest first. ``code`` is made from the kind of error and where it happened, so the
    same bug has the same code in every report."""
    found, at, lines, i = [], "", log.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("-- 20"):
            at = line[3:]
        elif line.startswith("Traceback (most recent call last)"):
            frames, last, start = [], "", i
            while i < len(lines):   # this exception and any that followed from it
                i += 1
                part = []
                while i < len(lines) and (lines[i].startswith(" ") or lines[i].startswith("-- 20")):
                    if m := re.match(r'\s+File "([^"]+)", line (\d+), in (\S+)', lines[i]):
                        part.append(m.groups())
                    i += 1
                last = lines[i] if i < len(lines) else last
                frames = frames or part      # the first one is the cause
                j = i + 1
                while j < len(lines) and lines[j].strip() in ("", '"""'):
                    j += 1
                if j < len(lines) and lines[j].startswith(_CHAIN):
                    while j < len(lines) and not lines[j].startswith("Traceback"):
                        j += 1
                    i = j
                    continue
                break
            ours = [f for f in frames if f[0].startswith("app/")] or frames
            where = f"{ours[-1][0]}:{ours[-1][1]} in {ours[-1][2]}" if ours else "?"
            path = " > ".join(f"{f[0].removeprefix('app/')}:{f[1]}" for f in frames[-6:])
            kind = last.split(":")[0]
            found.append({"at": at, "what": last[:400], "where": where, "path": path, "line": start,
                          "code": _code(kind, *(ours[-1][0::2] if ours else ()))})
        elif line.startswith("Fatal Python error"):
            stack = [m.groups() for m in (re.match(r'\s+File "([^"]+)", line (\d+) in (\S+)', x)
                                          for x in lines[i:i + 40]) if m]
            ours = next((f for f in stack if f[0].startswith("app/")), None)
            found.append({"at": at, "what": "CRASH: " + line[20:].strip(), "path": "", "line": i,
                          "where": f"{ours[0]}:{ours[1]} in {ours[2]}" if ours else "?",
                          "code": _code(line, *(ours[0::2] if ours else ()))})
        elif line.startswith(("! ", "Cull: ")):
            what = line.removeprefix("! ")
            found.append({"at": at, "what": what[:400], "where": "", "path": "", "line": i,
                          "code": _code(re.sub(r"‹[^›]*›|\d+", "", what))})
        i += 1
    return found


def _tail(size: int = 300_000) -> str:
    try:
        with open(LOG, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - size))
            return f.read().decode("utf-8", "replace").replace("\r", "\n")
    except OSError:
        return ""


def mac() -> str:
    if not platform.mac_ver()[0]:
        return platform.platform(terse=True)
    parts = [f"macOS {platform.mac_ver()[0]}"]
    try:
        r = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string", "hw.memsize"],
                           capture_output=True, text=True, timeout=3)
        chip, memory = r.stdout.strip().splitlines()
        parts += [chip, f"{int(memory) // 2**30} GB memory"]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return ", ".join(parts)


def _free(folder: str) -> str:
    parts = []
    try:
        import psutil
        parts.append(f"{psutil.virtual_memory().available / 2**30:.1f} GB memory")
    except Exception:  # noqa: BLE001
        pass
    try:
        parts.append(f"{shutil.disk_usage(folder).free / 1e9:.0f} GB disk")
    except OSError:
        pass
    return ", ".join(parts)


def _photo(im: dict, defaults: dict) -> list[str]:
    ext = os.path.splitext(str(im.get("name", "")))[1].lower()
    size = f"{im['src_w']}×{im['src_h']}" if im.get("src_w") else "size unknown"
    changed = {k: v for k, v in (im.get("settings") or {}).items() if k in defaults and v != defaults[k]}
    if "heal" in changed:   # brush strokes, and what was typed for Generate
        changed["heal"] = f"{len(changed['heal'])} removals"
    out = [f"Photo:     {ext or 'no extension'}, {size}, {im.get('status')}"]
    if im.get("error"):
        out.append(f"           error: {im['error']}")
    return out + [f"Settings:  {json.dumps(changed)[:1500] if changed else 'all standard'}"]


def build(version: str, page: dict | None = None, app=None, defaults: dict | None = None) -> dict:
    """The report's code and its text, exactly as it will be sent. ``page``: what the window knows (screen, photo)."""
    page = page or {}
    ident = "FX-" + "".join(secrets.choice("23456789ABCDEFGHJKMNPQRSTUVWXYZ") for _ in range(4))
    cat = getattr(app, "catalog", None)
    cull = getattr(app, "cull", None)
    folders = [getattr(cat, "folder", None), getattr(cull, "root", None)]
    with_prefs = getattr(getattr(app, "prefs", None), "data", {})
    folders += [*with_prefs.get("recent", []), *with_prefs.get("cull_recent", [])]

    names = {n for im in (cat.images.values() if cat else ()) for n in (im["name"], os.path.basename(im["name"]))}

    log = hide(_tail(), folders, names).strip("\n").split("\n")
    # only the last few times the app was open: older errors are from older versions
    starts = [i for i, x in enumerate(log) if re.match(r"Foxden \d", x)]
    log = log[starts[-3]:] if len(starts) >= 3 else log
    # Python's underlining and its harmless note at every quit only take room
    log = [x for x in log if not re.fullmatch(r"\s+[~^\s.]*[~^]+[~^\s]*|\s+warnings\.warn\(", x)
           and "UserWarning: resource_tracker:" not in x]
    groups: dict[str, dict] = collections.OrderedDict()
    for p in reversed(problems("\n".join(log))):
        g = groups.setdefault(p["code"], {**p, "count": 0})
        g["count"] += 1
    errors = list(groups.values())

    size = lambda k: str(page.get(k, ""))[:120]  # noqa: E731
    head = [f"FOXDEN BUG REPORT {ident}", f"Newest:    [{errors[0]['code']}] {errors[0]['what'][:200]}" if errors else
            "Newest:    no errors in the log", "",
            f"App:       Foxden {version}, open for {(time.time() - STARTED) / 60:.0f} min",
            f"Mac:       {mac()}; free: {_free(os.path.expanduser('~'))}",
            f"Time:      {time.strftime('%Y-%m-%d %H:%M:%S %z')}",
            f"Screen:    {size('view') or '?'}, window {size('window') or '?'}, graphics {size('gpu') or '?'}"]
    if cat:
        n = collections.Counter(im.get("status") for im in cat.images.values())
        head.append(f"Library:   {len(cat.images)} photos ({', '.join(f'{v} {k}' for k, v in n.items())})")
        im = cat.images.get(str(page.get("photo")))
        if im:
            head += _photo(im, defaults or {})
    jobs = app.jobs_public() if app else []
    if jobs:
        j = jobs[0]
        head.append(f"Exports:   last one: {j['done']} of {j['total']} done, {j['failed']} failed or cancelled")
    body = ["", f"ERRORS, newest first ({len(errors)} different)"]
    for g in errors[:12]:
        body.append(f"[{g['code']}] {g['count']}x, last {g['at'] or 'time unknown'}: {g['what']}")
        if g["where"]:
            body.append(f"       at {g['where']}")
        if g["path"]:
            body.append(f"       via {g['path']}")
    if not errors:
        body.append("none")
    text = hide("\n".join(head + body), folders, names)[:MAX_REPORT * 2 // 3]
    room, keep = MAX_REPORT - len(text) - 40, []
    for line in reversed(log):
        room -= len(line) + 1
        if room < 0:
            break
        keep.append(line)
    return {"id": ident, "text": text + "\n\nEND OF THE LOG\n" + ("\n".join(reversed(keep)) or "(empty)")}
