"""Bug reports and feature requests, sent from the app to the owner's private Google Form.

A form needs no account from the person writing and keeps the owner's email address out of this public code. The report
(see report.py) goes in a text answer: file uploads would make people sign in to Google.
"""
from __future__ import annotations

import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

import report

# From the form's "Get pre-filled link": the long id in its address, and the entry.NUMBER of each question.
# All four questions are text questions (Message and Report are Paragraph), and the form must not require signing in.
# While FORM_ID is empty, the app hides its Feedback button.
FORM_ID = "1FAIpQLSefrNx-UFvqVANYfIJEdhLlVPwtuNmxYDxxNvBCaTcEMO2VWw"
ENTRIES = {"kind": "1291074467", "message": "1561904416", "contact": "298381094", "report": "413061315"}
FORM_URL = os.environ.get("SPEKTRA_FEEDBACK_URL") or (
    f"https://docs.google.com/forms/d/e/{FORM_ID}" if FORM_ID else "")

KINDS = {"bug": "Bug", "feature": "Feature request"}
MAX_MESSAGE = 3000   # also keeps the pre-filled link short enough for browsers


class FeedbackError(Exception):
    pass


def available() -> bool:
    return bool(FORM_URL)


def _fields(body: dict, version: str) -> dict:
    message = str(body.get("message", "")).strip()
    if not message:
        raise FeedbackError("Write a few words first.")
    if len(message) > MAX_MESSAGE:
        raise FeedbackError(f"That's a bit long. Please keep it under {MAX_MESSAGE:,} characters.")
    values = {"kind": KINDS.get(body.get("kind"), KINDS["bug"]), "message": message,
              "contact": str(body.get("contact", "")).strip()[:200],
              "report": str(body.get("report") or f"Foxden {version}")[:report.MAX_REPORT + 500]}
    return {f"entry.{ENTRIES[k]}" if ENTRIES[k] else k: v for k, v in values.items() if v}


def form_link(body: dict, version: str) -> str:
    """The form's own page with the answers filled in, for when sending from the app doesn't work."""
    # an address can't hold the whole report: send its summary, without the log
    short = str(body.get("report") or "").split("\n\nEND OF THE LOG")[0][:1500]
    return FORM_URL + "/viewform?" + urllib.parse.urlencode(
        {"usp": "pp_url", **_fields({**body, "report": short}, version)})


def send(body: dict, version: str) -> None:
    if not available():
        raise FeedbackError("Feedback isn't set up in this version.")
    data = urllib.parse.urlencode(_fields(body, version)).encode()
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        ctx = ssl.create_default_context()
    req = urllib.request.Request(FORM_URL + "/formResponse", data=data, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
            page = r.read(2_000_000).decode("utf-8", "replace")
            # a closed form or one that asks for a sign-in answers with another page, not an error
            ok = r.url.split("?")[0].endswith("/formResponse") and not re.search(r'name="entry\.\d+', page)
    except urllib.error.HTTPError:
        ok = False
    except OSError:
        raise FeedbackError("Couldn't send it. Check your internet connection and try again.") from None
    if not ok:
        raise FeedbackError("The feedback form didn't accept it.")
