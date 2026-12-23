"""Read a company / staff / vehicle document with Claude: type, holder, number,
issue and expiry date. The staff member checks what was read before saving.

The API key is entered by an admin in Settings (app_settings
"anthropic_api_key"). Uses the standard library only.
"""
import base64
import io
import json
import re
import urllib.error
import urllib.request
from datetime import date

from fastapi import HTTPException

from app import models

KEY = "anthropic_api_key"
URL = "https://api.anthropic.com/v1/messages"
MODELS = ("claude-haiku-5-5", "claude-haiku-4-5")  # small, fast and cheap; first one that answers

PROMPT = """This is a scan of an official document held by a company in the UAE
(company document, staff document, or vehicle document).
Read it and reply with ONLY a JSON object, no other text:
{"category": "company" | "staff" | "vehicle",
 "doc_type": short English name, preferably one of: %s,
 "holder": company name, person's full name (as printed, in English), or vehicle plate number,
 "number": the document's own number (licence no., ID no., passport no., policy no., plate no. ...),
 "issue_date": "YYYY-MM-DD" or null,
 "expiry_date": "YYYY-MM-DD" or null}
Use null for anything not on the document. Dates may be printed as DD/MM/YYYY: convert them.
For an Emirates ID give the ID number (784-....). For a vehicle registration (Mulkiya) the holder is the plate."""

TYPES = ["Trade Licence", "VAT Certificate", "Chamber of Commerce", "Establishment Card (Immigration)",
         "Establishment Card (MOHRE)", "Tenancy Contract (Ejari)", "Office Insurance", "Workmen Compensation Insurance",
         "Third Party Liability Insurance", "Civil Defence Certificate", "ESMA / ECAS Certificate", "ISO Certificate",
         "Bank Guarantee", "Corporate Tax Certificate", "Passport", "Residence Visa", "Emirates ID", "Labour Card / Work Permit", "Medical Insurance",
         "Driving Licence", "Labour Contract", "Registration (Mulkiya)", "Vehicle Insurance", "Vehicle Test"]


def get_key(db):
    row = db.get(models.AppSetting, KEY)
    return (row.value or "").strip() if row else ""


def masked(key):
    return f"{key[:7]}…{key[-4:]}" if len(key) > 14 else ("set" if key else "")


def _content(data, ext):
    if ext == ".pdf":
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                               "data": base64.b64encode(data).decode()}}
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im.thumbnail((2000, 2000))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(buf.getvalue()).decode()}}


def _call(key, model, content):
    body = json.dumps({"model": model, "max_tokens": 400, "messages": [
        {"role": "user", "content": [content, {"type": "text", "text": PROMPT % ", ".join(TYPES)}]}]}).encode()
    req = urllib.request.Request(URL, data=body, method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.loads(r.read())
    return "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")


def _ask(key, content):
    last = None
    for model in MODELS:
        try:
            return _call(key, model, content)
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = json.loads(e.read()).get("error", {}).get("message", "")
            except Exception:
                pass
            if e.code == 401:
                raise HTTPException(status_code=400, detail="The AI key in Settings was refused - check it")
            if e.code == 404 or "model" in detail.lower():
                last = detail or f"model {model} not available"
                continue
            raise HTTPException(status_code=502, detail=f"AI reading failed: {detail or e.code}")
        except (urllib.error.URLError, TimeoutError) as e:
            raise HTTPException(status_code=502, detail=f"Couldn't reach the AI service: {getattr(e, 'reason', e)}")
    raise HTTPException(status_code=502, detail=f"AI reading failed: {last}")


def _iso(v):
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except ValueError:
        return None


def read(db, data, ext):
    key = get_key(db)
    if not key:
        raise HTTPException(status_code=400, detail="Add the AI reading key in Settings first")
    text = _ask(key, _content(data, ext))
    m = re.search(r"\{.*\}", text, re.S)
    try:
        raw = json.loads(m.group(0)) if m else {}
    except ValueError:
        raw = {}
    clean = lambda v, n: (str(v).strip()[:n] or None) if v not in (None, "", "null") else None  # noqa: E731
    cat = raw.get("category") if raw.get("category") in ("company", "staff", "vehicle") else None
    return {"category": cat, "doc_type": clean(raw.get("doc_type"), 120), "holder": clean(raw.get("holder"), 255),
            "number": clean(raw.get("number"), 120), "issue_date": _iso(raw.get("issue_date")),
            "expiry_date": _iso(raw.get("expiry_date"))}
