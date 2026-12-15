"""FLUX.1 Fill [pro] client (Black Forest Labs) for generative fill.

A true inpainting model: it takes the photo, a mask (white = fill) and a prompt.
Billing is prepaid credits (1 credit = $0.01) bought at dashboard.bfl.ai, so spending stops when
credits run out. The API key lives in the macOS Keychain (or the BFL_API_KEY environment variable).
"""
from __future__ import annotations

import base64
import json
import os
import random
import subprocess
import time
import urllib.error
import urllib.request

BASE = "https://api.bfl.ai/v1"
MODEL = "flux-pro-1.0-fill"
LABEL = "FLUX.1 Fill [pro] — made for masked fills, ~5¢/image"
KEYCHAIN_SERVICE = "Spektra Gallery AI - FLUX (Black Forest Labs) API key"
KEYCHAIN_ACCOUNT = "bfl"


class FluxError(Exception):
    pass


# -- key storage (same approach as gemini.py) ---------------------------------

def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def get_key() -> str | None:
    env = os.environ.get("BFL_API_KEY")
    if env:
        return env.strip()
    r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
                       capture_output=True, text=True, timeout=20)
    return r.stdout.strip() or None


def set_key(key: str) -> None:
    key = key.strip()
    if not key or any(c.isspace() for c in key) or len(key) > 400:
        raise FluxError("That doesn't look like an API key.")
    # `security -i` reads the command from stdin, so the key never appears in a process list
    r = subprocess.run(["security", "-i"], input=f"add-generic-password -U -s {_q(KEYCHAIN_SERVICE)} "
                       f"-a {_q(KEYCHAIN_ACCOUNT)} -w {_q(key)}\n", capture_output=True, text=True, timeout=20)
    if r.returncode != 0 and "error" in (r.stderr or "").lower():
        raise FluxError("Couldn't save the key to the Keychain: " + r.stderr.strip()[:200])


def delete_key() -> None:
    subprocess.run(["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT],
                   capture_output=True, text=True, timeout=20)


# -- HTTP ------------------------------------------------------------------------

def _req(method: str, url: str, key: str | None, body: dict | None = None, timeout: float = 60):
    headers = {"accept": "application/json", "User-Agent": "SpektraGalleryAI/1.0"}
    if key:
        headers["x-key"] = key
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, raw
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""
    except urllib.error.URLError as e:
        raise FluxError(f"Couldn't reach Black Forest Labs: {e.reason}") from e
    except TimeoutError as e:
        raise FluxError("FLUX took too long to answer.") from e


def _json(raw: bytes) -> dict:
    try:
        return json.loads(raw or b"{}")
    except Exception:
        return {}


def _err(code: int, raw: bytes) -> str:
    p = _json(raw)
    detail = p.get("detail") if isinstance(p, dict) else None
    if isinstance(detail, list):
        detail = "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail)
    detail = str(detail or p.get("message", "") if isinstance(p, dict) else "")[:300]
    if code in (401, 403) or "api key" in detail.lower():
        return "Black Forest Labs rejected the API key. Check it in AI Remove → ⚙︎ AI services."
    if code == 402:
        return "Out of FLUX credits. Add credits at dashboard.bfl.ai (API → Credits)."
    if code == 429:
        return "Too many FLUX jobs at once — try again in a moment, or use fewer variations."
    return f"FLUX error {code}: {detail or 'unknown'}"


def check_key(key: str) -> float | None:
    """Validate a key without spending anything; returns the remaining credit balance (1 credit = $0.01)."""
    code, raw = _req("GET", f"{BASE}/credits", key.strip(), timeout=30)
    if code == 200:
        p = _json(raw)
        for k in ("credits", "balance", "remaining_credits"):
            if isinstance(p.get(k), (int, float)):
                return float(p[k])
        return None
    raise FluxError(_err(code, raw))


def fill(key: str, prompt: str, photo_png: bytes, mask_png: bytes, timeout: float = 240) -> bytes:
    """Run one FLUX.1 Fill [pro] job and return the image bytes."""
    body = {
        "image": base64.b64encode(photo_png).decode(),
        "mask": base64.b64encode(mask_png).decode(),
        "prompt": prompt.strip() or ("seamless natural continuation of the surrounding background, "
                                     "nothing new, matching texture and lighting"),
        "steps": 50,
        "guidance": 30,
        "seed": random.randint(1, 2**31 - 1),
        "output_format": "png",
        "safety_tolerance": 2,
        "prompt_upsampling": False,
    }
    code, raw = _req("POST", f"{BASE}/{MODEL}", key, body, timeout=60)
    if code != 200:
        raise FluxError(_err(code, raw))
    sub = _json(raw)
    poll = sub.get("polling_url") or f"{BASE}/get_result?id={sub.get('id', '')}"
    t0 = time.time()
    delay = 0.6
    while time.time() - t0 < timeout:
        time.sleep(delay)
        delay = min(delay * 1.15, 2.0)
        code, raw = _req("GET", poll, key, timeout=30)
        if code != 200:
            if code in (401, 402, 403, 429):
                raise FluxError(_err(code, raw))
            continue
        res = _json(raw)
        status = res.get("status", "")
        if status == "Ready":
            url = (res.get("result") or {}).get("sample")
            if not url:
                raise FluxError("FLUX finished but returned no image.")
            c2, img = _req("GET", url, None, timeout=60)   # signed URL, valid ~10 minutes
            if c2 != 200 or not img:
                raise FluxError(f"Couldn't download the FLUX result (error {c2}).")
            return img
        if status in ("Request Moderated", "Content Moderated"):
            raise FluxError("FLUX's safety filter declined this edit. Try a different prompt or area.")
        if status in ("Error", "Failed", "Task not found", "No Card Generated"):
            raise FluxError(f"FLUX couldn't complete this fill ({status}).")
    raise FluxError("FLUX took too long (over 4 minutes).")
