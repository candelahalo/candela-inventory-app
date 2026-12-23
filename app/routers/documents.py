"""Company, staff and vehicle documents that expire: trade licence, VAT,
insurance, visas, Emirates IDs, vehicle registration... Admin only.

Each document has an expiry date and how many days before it to start
reminding. The dashboard shows what is expired or due; this page lists them
all, keeps the scan, and records renewals (new dates and file)."""
import calendar
import json
import os
import uuid
from datetime import date
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import auth, doc_reader, models
from app.database import get_db
from app.utils import log_activity

router = APIRouter(prefix="/documents", tags=["Company documents"])

DOC_DIR = Path("private_uploads/company_docs")
TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
MAX = 20 * 1024 * 1024
CATEGORIES = ("company", "staff", "vehicle")


def _state(d, today=None):
    """expired / due / ok / none, and days left."""
    today = today or date.today()
    if not d.expiry_date:
        return "none", None
    left = (d.expiry_date - today).days
    if left < 0:
        return "expired", left
    if left <= (d.remind_days if d.remind_days is not None else 30):
        return "due", left
    return "ok", left


def _out(d):
    st, left = _state(d)
    return {"id": d.id, "category": d.category, "doc_type": d.doc_type, "holder": d.holder, "number": d.number,
            "issue_date": d.issue_date.isoformat() if d.issue_date else None,
            "expiry_date": d.expiry_date.isoformat() if d.expiry_date else None,
            "remind_days": d.remind_days, "notes": d.notes, "filename": d.filename,
            "company": d.company, "issued_by": d.issued_by, "extra": d.extra or {},
            "renewal_fee": d.renewal_fee, "repeat_months": d.repeat_months or 0,
            "state": st, "days_left": left, "updated_by": d.updated_by,
            "updated_at": d.updated_at.isoformat() if d.updated_at else None}


def _label(d):
    return " — ".join(x for x in (d.doc_type, d.holder) if x)


def _date(v, what):
    v = (v or "").strip()
    if not v:
        return None
    try:
        return date.fromisoformat(v[:10])
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{what}: use a date like 2027-03-31")


def _save_file(file: UploadFile):
    name = os.path.basename(file.filename or "document.pdf").strip() or "document.pdf"
    ext = os.path.splitext(name)[1].lower()
    if ext not in TYPES:
        raise HTTPException(status_code=400, detail="Attach a PDF, JPG or PNG")
    data = file.file.read(MAX + 1)
    if len(data) > MAX:
        raise HTTPException(status_code=413, detail="That file is over 20 MB")
    head = data[:8]
    ok = (ext == ".pdf" and data.lstrip()[:5].startswith(b"%PDF")) \
        or (ext in (".jpg", ".jpeg") and head[:3] == b"\xff\xd8\xff") or (ext == ".png" and head == b"\x89PNG\r\n\x1a\n")
    if not ok:
        raise HTTPException(status_code=400, detail="That file isn't a real PDF / JPG / PNG")
    DOC_DIR.mkdir(parents=True, exist_ok=True)
    path = DOC_DIR / f"{uuid.uuid4().hex[:16]}{ext}"
    path.write_bytes(data)
    return name[:255], str(path)


def _drop_file(path):
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _apply(d, category, doc_type, holder, number, issue_date, expiry_date, remind_days, notes,
           company="", issued_by="", extra="", renewal_fee="", repeat_months=0):
    category = (category or "company").strip().lower()
    if category not in CATEGORIES:
        raise HTTPException(status_code=400, detail="Category must be company, staff or vehicle")
    doc_type = (doc_type or "").strip()
    if not doc_type:
        raise HTTPException(status_code=400, detail="Say what the document is (e.g. Trade Licence)")
    if remind_days is None or remind_days < 0 or remind_days > 365:
        raise HTTPException(status_code=400, detail="Remind days must be between 0 and 365")
    d.category, d.doc_type = category, doc_type[:120]
    d.holder = (holder or "").strip()[:255] or None
    d.number = (number or "").strip()[:120] or None
    d.issue_date = _date(issue_date, "Issue date")
    d.expiry_date = _date(expiry_date, "Expiry date")
    if d.issue_date and d.expiry_date and d.expiry_date < d.issue_date:
        raise HTTPException(status_code=400, detail="The expiry date is before the issue date")
    d.remind_days = remind_days
    d.notes = (notes or "").strip() or None
    d.company = (company or "").strip()[:120] or None
    d.issued_by = (issued_by or "").strip()[:120] or None
    try:
        ex = json.loads(extra) if extra else {}
    except ValueError:
        raise HTTPException(status_code=400, detail="Other numbers are not readable")
    d.extra = {str(k)[:40]: str(v).strip()[:120] for k, v in (ex or {}).items() if str(v or "").strip()} or None
    fee = (renewal_fee or "").strip().replace(",", "")
    try:
        d.renewal_fee = round(float(fee), 2) if fee else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Renewal fee: use a number, e.g. 13070")
    if d.renewal_fee is not None and d.renewal_fee < 0:
        raise HTTPException(status_code=400, detail="Renewal fee can't be below 0")
    if repeat_months not in (0, 1, 3, 6, 12, None):
        raise HTTPException(status_code=400, detail="Repeats: every 1, 3, 6 or 12 months")
    d.repeat_months = repeat_months or None


@router.get("/")
def list_documents(db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    rows = db.query(models.CompanyDocument).all()
    order = {"expired": 0, "due": 1, "ok": 2, "none": 3}
    out = [_out(d) for d in rows]
    out.sort(key=lambda x: (order[x["state"]], x["expiry_date"] or "9999", x["doc_type"].lower()))
    return out


@router.get("/alerts")
def alerts(db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    """What the dashboard shows: expired and due documents."""
    items = [x for x in list_documents(db, current) if x["state"] in ("expired", "due")]
    return {"expired": sum(1 for x in items if x["state"] == "expired"),
            "due": sum(1 for x in items if x["state"] == "due"), "items": items}


@router.post("/", status_code=201)
def create_document(category: str = Form("company"), doc_type: str = Form(...), holder: str = Form(""),
                    number: str = Form(""), issue_date: str = Form(""), expiry_date: str = Form(""),
                    remind_days: int = Form(30), notes: str = Form(""), company: str = Form(""),
                    issued_by: str = Form(""), extra: str = Form(""), renewal_fee: str = Form(""),
                    repeat_months: int = Form(0), file: Optional[UploadFile] = File(None),
                    db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    d = models.CompanyDocument()
    _apply(d, category, doc_type, holder, number, issue_date, expiry_date, remind_days, notes,
           company, issued_by, extra, renewal_fee, repeat_months)
    if file is not None and file.filename:
        d.filename, d.path = _save_file(file)
    d.updated_by = current.username
    db.add(d)
    db.flush()
    log_activity(db, current.username, "document", d.id, _label(d), "created",
                 f"expires {d.expiry_date.isoformat()}" if d.expiry_date else "no expiry")
    db.commit()
    db.refresh(d)
    return _out(d)


# Document types: editable list (Documents → Document types). Each type says which group it is in,
# what its number is called, its other numbers, who issues it, whether its date repeats, and when to remind.
TYPES_KEY = "document_types"
DEFAULT_TYPES = [
    {"name": "Trade Licence", "group": "company", "number": "Licence no.", "fields": ["Register no.", "DCCI membership no."], "issued_by": "Dubai DET", "remind": 30},
    {"name": "Establishment Card (Immigration)", "group": "company", "number": "Card no.", "issued_by": "GDRFA", "remind": 30},
    {"name": "Establishment Card (MOHRE)", "group": "company", "number": "Card no.", "issued_by": "MOHRE", "remind": 30},
    {"name": "VAT Return", "group": "company", "number": "TRN", "issued_by": "FTA", "repeat": 3, "remind": 14},
    {"name": "Corporate Tax Return", "group": "company", "number": "TRN", "issued_by": "FTA", "repeat": 12, "remind": 30},
    {"name": "Chamber of Commerce", "group": "company", "number": "Membership no.", "issued_by": "Dubai Chambers", "remind": 30},
    {"name": "Tenancy Contract (Ejari)", "group": "company", "number": "Ejari no.", "remind": 60},
    {"name": "Office Insurance", "group": "company", "number": "Policy no.", "remind": 30},
    {"name": "Workmen Compensation Insurance", "group": "company", "number": "Policy no.", "remind": 30},
    {"name": "Third Party Liability Insurance", "group": "company", "number": "Policy no.", "remind": 30},
    {"name": "Civil Defence Certificate", "group": "company", "number": "Certificate no.", "remind": 30},
    {"name": "Bank Guarantee", "group": "company", "number": "BG no.", "fields": ["Project"], "remind": 30},
    {"name": "Passport", "group": "staff", "number": "Passport no.", "remind": 180},
    {"name": "Residence Visa", "group": "staff", "number": "File no.", "fields": ["Sponsor"], "issued_by": "ICP", "remind": 60},
    {"name": "Emirates ID", "group": "staff", "number": "ID no.", "fields": ["Card no."], "issued_by": "ICP", "remind": 60},
    {"name": "Labour Card / Work Permit", "group": "staff", "number": "Work permit no.", "issued_by": "MOHRE", "remind": 60},
    {"name": "Medical Insurance", "group": "staff", "number": "Policy no.", "remind": 30},
    {"name": "Driving Licence", "group": "staff", "number": "Licence no.", "issued_by": "RTA", "remind": 30},
    {"name": "Registration (Mulkiya)", "group": "vehicle", "number": "Plate no.", "fields": ["Traffic file no."], "issued_by": "RTA", "remind": 30},
    {"name": "Vehicle Insurance", "group": "vehicle", "number": "Policy no.", "remind": 30},
]


def _types(db):
    row = db.get(models.AppSetting, TYPES_KEY)
    if row and row.value:
        try:
            return json.loads(row.value)
        except ValueError:
            pass
    return DEFAULT_TYPES


@router.get("/types")
def list_types(db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    return _types(db)


class TypeIn(BaseModel):
    name: str
    group: str = "company"
    number: str = ""
    fields: list = []
    issued_by: str = ""
    repeat: int = 0
    remind: int = 30


@router.put("/types")
def save_types(payload: list[TypeIn], db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    out, seen = [], set()
    for t in payload:
        name = t.name.strip()[:120]
        if not name:
            continue
        if name.lower() in seen:
            raise HTTPException(status_code=400, detail=f"'{name}' is listed twice")
        seen.add(name.lower())
        if t.group not in CATEGORIES:
            raise HTTPException(status_code=400, detail=f"{name}: group must be company, staff or vehicle")
        if t.repeat not in (0, 1, 3, 6, 12):
            raise HTTPException(status_code=400, detail=f"{name}: repeats every 1, 3, 6 or 12 months")
        if not 0 <= t.remind <= 365:
            raise HTTPException(status_code=400, detail=f"{name}: remind days between 0 and 365")
        item = {"name": name, "group": t.group, "number": t.number.strip()[:40], "remind": t.remind}
        fields = [str(f).strip()[:40] for f in t.fields if str(f).strip()][:6]
        if fields:
            item["fields"] = fields
        if t.issued_by.strip():
            item["issued_by"] = t.issued_by.strip()[:120]
        if t.repeat:
            item["repeat"] = t.repeat
        out.append(item)
    row = db.get(models.AppSetting, TYPES_KEY) or models.AppSetting(key=TYPES_KEY)
    row.value = json.dumps(out)
    db.add(row)
    log_activity(db, current.username, "settings", None, "Document types", "updated", f"{len(out)} types")
    db.commit()
    return out


class AiKeyIn(BaseModel):
    key: str = ""


@router.get("/ai")
def ai_status(db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    key = doc_reader.get_key(db)
    return {"enabled": bool(key), "key": doc_reader.masked(key)}


@router.put("/ai")
def ai_set_key(payload: AiKeyIn, db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    key = payload.key.strip()
    if key and not key.startswith("sk-ant-"):
        raise HTTPException(status_code=400, detail="That doesn't look like an Anthropic API key (it starts with sk-ant-)")
    row = db.get(models.AppSetting, doc_reader.KEY) or models.AppSetting(key=doc_reader.KEY)
    row.value = key
    db.add(row)
    log_activity(db, current.username, "settings", None, "AI document reading", "updated", "key set" if key else "key removed")
    db.commit()
    return {"enabled": bool(key), "key": doc_reader.masked(key)}


@router.post("/read")
def read_document(file: UploadFile = File(...), db: Session = Depends(get_db),
                  current: models.User = Depends(auth.require_admin)):
    """Read type, holder, number and dates off a scan. Nothing is saved."""
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in TYPES:
        raise HTTPException(status_code=400, detail="Attach a PDF, JPG or PNG")
    data = file.file.read(MAX + 1)
    if len(data) > MAX:
        raise HTTPException(status_code=413, detail="That file is over 20 MB")
    return doc_reader.read(db, data, ext)


@router.put("/{doc_id}")
def update_document(doc_id: int, category: str = Form("company"), doc_type: str = Form(...), holder: str = Form(""),
                    number: str = Form(""), issue_date: str = Form(""), expiry_date: str = Form(""),
                    remind_days: int = Form(30), notes: str = Form(""), company: str = Form(""),
                    issued_by: str = Form(""), extra: str = Form(""), renewal_fee: str = Form(""),
                    repeat_months: int = Form(0), file: Optional[UploadFile] = File(None),
                    renew: bool = Form(False), db: Session = Depends(get_db),
                    current: models.User = Depends(auth.require_admin)):
    """Edit, or renew (new number / dates / file: the old file is replaced)."""
    d = db.get(models.CompanyDocument, doc_id)
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    old_expiry = d.expiry_date
    _apply(d, category, doc_type, holder, number, issue_date, expiry_date, remind_days, notes,
           company, issued_by, extra, renewal_fee, repeat_months)
    if file is not None and file.filename:
        name, path = _save_file(file)
        _drop_file(d.path)
        d.filename, d.path = name, path
    d.updated_by = current.username
    if renew or (old_expiry and d.expiry_date and d.expiry_date > old_expiry):
        what = f"renewed: expiry {old_expiry.isoformat() if old_expiry else '—'} → {d.expiry_date.isoformat() if d.expiry_date else '—'}"
    else:
        what = "details updated"
    log_activity(db, current.username, "document", d.id, _label(d), "updated", what)
    db.commit()
    db.refresh(d)
    return _out(d)


def _add_months(d, months):
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    last = calendar.monthrange(y, m)[1]
    return d.replace(year=y, month=m, day=min(d.day, last))


@router.post("/{doc_id}/done")
def mark_done(doc_id: int, db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    """A repeating due date (e.g. VAT return) was done: move it to the next one."""
    d = db.get(models.CompanyDocument, doc_id)
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    if not d.repeat_months or not d.expiry_date:
        raise HTTPException(status_code=400, detail="This document has no repeating due date")
    old = d.expiry_date
    d.expiry_date = _add_months(old, d.repeat_months)
    d.updated_by = current.username
    log_activity(db, current.username, "document", d.id, _label(d), "done",
                 f"due {old.isoformat()} done; next due {d.expiry_date.isoformat()}")
    db.commit()
    db.refresh(d)
    return _out(d)


@router.delete("/{doc_id}", status_code=204)
def delete_document(doc_id: int, db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    d = db.get(models.CompanyDocument, doc_id)
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    log_activity(db, current.username, "document", d.id, _label(d), "deleted")
    path = d.path
    db.delete(d)
    db.commit()
    _drop_file(path)
    return None


@router.get("/{doc_id}/file")
def open_file(doc_id: int, token: str = Query(...), db: Session = Depends(get_db)):
    """The scan, opened in the browser via a download token (admins only)."""
    user = auth.get_download_user_from_token(token, db)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admins only")
    d = db.get(models.CompanyDocument, doc_id)
    if not d or not d.path or not os.path.exists(d.path):
        raise HTTPException(status_code=404, detail="File not found")
    ext = os.path.splitext(d.path)[1].lower()
    return FileResponse(d.path, media_type=TYPES.get(ext, "application/octet-stream"),
                        filename=d.filename or "document", content_disposition_type="inline")
