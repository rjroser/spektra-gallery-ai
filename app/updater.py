"""Signed, in-app updates for Foxden (formerly Spektra Gallery AI; the folder and repository names below must not change).

A release is a small zip of the editor's own code, published in a public GitHub repository next to
`latest.json` (the manifest) and `latest.json.sig` (its Ed25519 signature). The app only ever runs an
update whose manifest is signed by the publisher's key below, and whose every file matches that manifest.
Updates are unpacked in ~/Library/Application Support/SpektraGalleryAI/updates; the .app never changes.
This module is imported by boot.py from inside the .app, so the checks can't be replaced by an update.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import ssl
import tempfile
import time
import urllib.request
import zipfile

REPO = "rjroser/spektra-gallery-ai"
PUBLIC_KEY = "eogMgBsIfbjtfyxV5ko5IDi45kPUIjCgyiqzrxTT8QM="
BASE_URL = os.environ.get("SPEKTRA_UPDATE_URL") or f"https://raw.githubusercontent.com/{REPO}/main/updates/"
RUNTIME = 1   # raised when an update needs new libraries, i.e. a full download of the app
UPDATES = os.path.expanduser("~/Library/Application Support/SpektraGalleryAI/updates")
MAX_ZIP = 60_000_000


# ---- Ed25519 verification (RFC 8032), pure Python ------------------------------------------------
_p = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_d = -121665 * pow(121666, _p - 2, _p) % _p
_I = pow(2, (_p - 1) // 4, _p)


def _recover_x(y, sign):
    if y >= _p:
        return None
    x2 = (y * y - 1) * pow(_d * y * y + 1, _p - 2, _p) % _p
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_p + 3) // 8, _p)
    if (x * x - x2) % _p:
        x = x * _I % _p
    if (x * x - x2) % _p:
        return None
    return _p - x if (x & 1) != sign else x


def _add(P, Q):
    A = (P[1] - P[0]) * (Q[1] - Q[0]) % _p
    B = (P[1] + P[0]) * (Q[1] + Q[0]) % _p
    C = 2 * P[3] * Q[3] * _d % _p
    D = 2 * P[2] * Q[2] % _p
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _p, G * H % _p, F * G % _p, E * H % _p)


def _mul(s, P):
    Q = (0, 1, 1, 0)
    while s:
        if s & 1:
            Q = _add(Q, P)
        P = _add(P, P)
        s >>= 1
    return Q


def _decompress(b):
    y = int.from_bytes(b, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _p)


_By = 4 * pow(5, _p - 2, _p) % _p
_Bx = _recover_x(_By, 0)
_B = (_Bx, _By, 1, _Bx * _By % _p)


def verify(public: bytes, msg: bytes, sig: bytes) -> bool:
    if len(public) != 32 or len(sig) != 64:
        return False
    A, R = _decompress(public), _decompress(sig[:32])
    s = int.from_bytes(sig[32:], "little")
    if A is None or R is None or s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + public + msg).digest(), "little") % _L
    P, Q = _mul(s, _B), _add(R, _mul(h, A))
    return (P[0] * Q[2] - Q[0] * P[2]) % _p == 0 and (P[1] * Q[2] - Q[1] * P[2]) % _p == 0


# ---- manifests -------------------------------------------------------------------------------------
def vkey(v) -> tuple:
    return tuple(int(x) for x in str(v).split("."))


def read_version(folder: str) -> str:
    with open(os.path.join(folder, "VERSION")) as f:
        return f.read().strip()


def check_manifest(raw: bytes, sig_b64: bytes) -> dict:
    try:
        ok = verify(base64.b64decode(PUBLIC_KEY), raw, base64.b64decode(sig_b64))
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("This update isn't signed by the app's publisher, so it was not installed.")
    m = json.loads(raw)
    vkey(m["version"])
    for name in m["files"]:
        if name.startswith(("/", "\\")) or ".." in name.split("/") or "\\" in name:
            raise ValueError("The update contains an unsafe file name.")
    return m


def check_folder(folder: str) -> dict:
    """Full check of an unpacked update: signature, every file's hash, and no extra code."""
    with open(os.path.join(folder, "manifest.json"), "rb") as f:
        raw = f.read()
    with open(os.path.join(folder, "manifest.json.sig"), "rb") as f:
        m = check_manifest(raw, f.read())
    code = os.path.join(folder, "app")
    found = set()
    for d, _, names in os.walk(code):
        for n in names:
            found.add(os.path.relpath(os.path.join(d, n), code))
    if found != set(m["files"]):
        raise ValueError("The update's files don't match its manifest.")
    for name, digest in m["files"].items():
        with open(os.path.join(code, name), "rb") as f:
            if hashlib.sha256(f.read()).hexdigest() != digest:
                raise ValueError(f"The update file {name} is damaged.")
    return m


def _get(url: str, limit: int) -> bytes:
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": "SpektraGalleryAI", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("The update is larger than expected.")
    return data


def fetch_latest() -> tuple[dict, bytes, bytes]:
    # one file holds the manifest and its signature, so they can never be out of step
    box = json.loads(_get(BASE_URL + "latest.json", 1_000_000))
    raw, sig = box["manifest"].encode(), box["signature"].encode()
    return check_manifest(raw, sig), raw, sig


def install(m: dict, raw: bytes, sig: bytes) -> str:
    """Download, check and unpack an update. It takes effect the next time the app starts."""
    data = _get(BASE_URL + m["zip"], MAX_ZIP)
    if hashlib.sha256(data).hexdigest() != m["zip_sha256"]:
        raise ValueError("The download was damaged. Please try again.")
    os.makedirs(UPDATES, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".new-", dir=UPDATES)
    try:
        code = os.path.join(tmp, "app")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in m["files"]:
                dst = os.path.join(code, name)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with z.open(name) as src, open(dst, "wb") as out:
                    shutil.copyfileobj(src, out)
        for n, b in (("manifest.json", raw), ("manifest.json.sig", sig)):
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
        check_folder(tmp)
        final = os.path.join(UPDATES, m["version"])
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
        return final
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---- choosing what to run ----------------------------------------------------------------------------
def _tries(folder: str) -> int:
    try:
        with open(os.path.join(folder, "starting")) as f:
            return int(f.read() or 0)
    except (OSError, ValueError):
        return 0


def choose(bundled: str) -> str:
    """Folder of the newest usable code: a checked update, else the code inside the .app."""
    best, best_v = bundled, vkey(read_version(bundled))
    try:
        names = os.listdir(UPDATES)
    except OSError:
        return best
    for n in names:
        folder = os.path.join(UPDATES, n)
        try:
            v = vkey(n)
        except ValueError:
            if n.startswith(".new-") and time.time() - os.path.getmtime(folder) > 3600:
                shutil.rmtree(folder, ignore_errors=True)
            continue
        try:
            if v <= vkey(read_version(bundled)):
                continue   # the .app itself is newer. Kept: an older .app still installed runs its code from here, and
                           # would otherwise fall back to a version too old to keep all of today's edits
            if v <= best_v or _tries(folder) >= 2:          # an update that failed to start twice is skipped
                continue
            m = check_folder(folder)
            if vkey(m["version"]) == v and int(m.get("runtime", 1)) <= RUNTIME:
                best, best_v = os.path.join(folder, "app"), v
        except Exception as e:  # noqa: BLE001
            print(f"Skipping update {n}: {e}", flush=True)
    return best


def mark_starting(code: str) -> None:
    folder = os.path.dirname(code)
    if os.path.dirname(folder) == UPDATES:
        n = _tries(folder) + 1
        with open(os.path.join(folder, "starting"), "w") as f:
            f.write(str(n))


def mark_started(code: str) -> None:
    folder = os.path.dirname(code)
    if os.path.dirname(folder) == UPDATES:
        try:
            os.remove(os.path.join(folder, "starting"))
        except OSError:
            pass
