"""Gemini (Nano Banana) image-editing client for generative fill.

Uses only the standard library. Tries the Interactions API first (current docs) and falls back
to the older generateContent format, so it keeps working across API revisions.
The API key comes from the macOS Keychain (or the GEMINI_API_KEY environment variable).
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import urllib.error
import urllib.request

BASE = "https://generativelanguage.googleapis.com/v1beta"
KEYCHAIN_SERVICE = "Spektra Gallery AI - Gemini API key"
KEYCHAIN_ACCOUNT = "gemini"
# best first; used to order whatever the key actually has access to
PREFERRED = ["gemini-3-pro-image", "gemini-nano-banana-2.1", "gemini-3.1-flash-image", "gemini-3.1-flash-lite-image",
             "gemini-2.5-flash-image"]
DEFAULT_MODEL = PREFERRED[0]
MODEL_LABELS = {
    "gemini-3-pro-image": "Nano Banana Pro — best quality",
    "gemini-nano-banana-2.1": "Nano Banana 2.1 — fast, high quality",
    "gemini-3.1-flash-image": "Nano Banana 2 — fast",
    "gemini-3.1-flash-lite-image": "Nano Banana 2 Lite — fastest, cheapest",
    "gemini-2.5-flash-image": "Nano Banana (legacy)",
}


class GeminiError(Exception):
    pass


# -- key storage ---------------------------------------------------------------

def _security(cmd: str) -> subprocess.CompletedProcess:
    # `security -i` reads commands from stdin, so the key never appears in a process list
    return subprocess.run(["security", "-i"], input=cmd + "\n", capture_output=True, text=True, timeout=20)


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def get_key() -> str | None:
    env = os.environ.get("GEMINI_API_KEY")
    if env:
        return env.strip()
    r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
                       capture_output=True, text=True, timeout=20)
    key = r.stdout.strip()
    return key or None


def set_key(key: str) -> None:
    key = key.strip()
    if not key or any(c.isspace() for c in key) or len(key) > 400:
        raise GeminiError("That doesn't look like an API key.")
    r = _security(f"add-generic-password -U -s {_q(KEYCHAIN_SERVICE)} -a {_q(KEYCHAIN_ACCOUNT)} -w {_q(key)}")
    if r.returncode != 0 and "error" in (r.stderr or "").lower():
        raise GeminiError("Couldn't save the key to the Keychain: " + r.stderr.strip()[:200])


def delete_key() -> None:
    subprocess.run(["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT],
                   capture_output=True, text=True, timeout=20)


# -- HTTP ----------------------------------------------------------------------

def _request(method: str, url: str, key: str, body: dict | None = None, timeout: float = 180, extra=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"x-goog-api-key": key, "Content-Type": "application/json", "User-Agent": "SpektraGalleryAI/1.0"}
    headers.update(extra or {})
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read() or b"{}")
        except Exception:
            payload = {}
        return e.code, payload
    except urllib.error.URLError as e:
        raise GeminiError(f"Couldn't reach Gemini: {e.reason}") from e
    except TimeoutError as e:
        raise GeminiError("Gemini took too long to answer.") from e


def _err_text(code: int, payload: dict) -> str:
    err = payload.get("error") if isinstance(payload, dict) else None
    msg = (err or {}).get("message", "") if isinstance(err, dict) else str(err or "")
    status = (err or {}).get("status", "") if isinstance(err, dict) else ""
    low = msg.lower()
    if code in (401, 403) or "api key not valid" in low or "api_key_invalid" in low:
        return "Gemini rejected the API key. Check it in AI Remove → Gemini settings."
    if code == 429 and "free tier" in low:
        return ("Your Gemini project is on the Free Tier, which allows no image generations. Turn on billing for the "
                "project in Google AI Studio (Dashboard → Billing / “Set up billing”), then try again.")
    if code == 429 or status == "RESOURCE_EXHAUSTED":
        return "Gemini quota reached. Image models usually need billing enabled on the key (Google AI Studio)."
    if "billing" in low or "free tier" in low:
        return "This model needs billing enabled on your Gemini API key (Google AI Studio → Billing)."
    return f"Gemini error {code}: {msg[:300] or status or 'unknown'}"


def list_image_models(key: str) -> list[str]:
    code, payload = _request("GET", f"{BASE}/models?pageSize=1000", key, timeout=30)
    if code != 200:
        raise GeminiError(_err_text(code, payload))
    names = [m.get("name", "").split("/", 1)[-1] for m in payload.get("models", [])]
    img = [n for n in names if ("image" in n or "banana" in n) and not n.startswith("imagen")]
    order = {m: i for i, m in enumerate(PREFERRED)}
    return sorted(set(img), key=lambda n: (order.get(n, 99), n))


def _find_image(payload) -> tuple[bytes | None, str]:
    """Pull the first image out of any known response shape; also return any text."""
    texts: list[str] = []
    found: list[str] = []

    def walk(o):
        if isinstance(o, dict):
            t = o.get("type")
            if t == "image" and isinstance(o.get("data"), str):
                found.append(o["data"])
            for k in ("inline_data", "inlineData"):
                if isinstance(o.get(k), dict) and isinstance(o[k].get("data"), str):
                    found.append(o[k]["data"])
            if isinstance(o.get("text"), str) and (t in (None, "text")):
                texts.append(o["text"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    if isinstance(payload, dict) and isinstance(payload.get("output_image"), dict):
        found.append(payload["output_image"].get("data", ""))
    walk(payload)
    for d in found:
        if d:
            return base64.b64decode(d), " ".join(texts)
    return None, " ".join(texts)


def edit_image(key: str, model: str, prompt: str, images_png: list[bytes]) -> bytes:
    """Return edited image bytes (PNG/JPEG) from Gemini."""
    b64 = [base64.b64encode(p).decode() for p in images_png]
    body_new = {
        "model": model,
        "input": [{"type": "text", "text": prompt}] + [{"type": "image", "mime_type": "image/png", "data": d} for d in b64],
        "response_format": {"type": "image", "mime_type": "image/jpeg", "aspect_ratio": "1:1", "image_size": "1K"},
    }
    code, payload = _request("POST", f"{BASE}/interactions", key, body_new, extra={"Api-Revision": "2026-05-20"})
    if code == 200:
        img, text = _find_image(payload)
        if img:
            return img
        raise GeminiError("Gemini didn't return an image" + (f": {text[:240]}" if text else " (it may have declined this edit)."))
    if code in (401, 403, 429):
        raise GeminiError(_err_text(code, payload))
    # fall back to the generateContent format
    body_old = {
        "contents": [{"role": "user", "parts": [{"text": prompt}] +
                      [{"inline_data": {"mime_type": "image/png", "data": d}} for d in b64]}],
        "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "1:1"}},
    }
    code2, payload2 = _request("POST", f"{BASE}/models/{model}:generateContent", key, body_old)
    if code2 == 200:
        img, text = _find_image(payload2)
        if img:
            return img
        reason = ""
        try:
            reason = payload2["candidates"][0].get("finishReason", "")
        except Exception:
            pass
        raise GeminiError("Gemini didn't return an image" + (f" ({reason})" if reason else "") + (f": {text[:240]}" if text else "."))
    raise GeminiError(_err_text(code2, payload2) if code2 not in (404,) else _err_text(code, payload))


def fill_prompt(user_prompt: str) -> str:
    what = user_prompt.strip() or ("remove whatever is there and fill it with the natural continuation of the "
                                   "surrounding scene, as if it had never been there")
    return ("You are retouching a photograph. Image 1 is the photo. Image 2 is a black-and-white mask of the same size: "
            "the WHITE area is the only region you may change; everything under the BLACK area must stay exactly as it is. "
            f"In the white region: {what}. "
            "Make the edit invisible: match the photo's perspective, scale, lighting direction, shadows, colour, contrast, "
            "sharpness, depth of field and noise. Return the complete edited photo with exactly the same framing as Image 1 "
            "(square), with no borders, captions or text.")
