"""Company, staff and vehicle documents that expire: trade licence, VAT,
insurance, visas, Emirates IDs, vehicle registration... Admin only.

Each document has an expiry date and how many days before it to start
reminding. The dashboard shows what is expired or due; this page lists them
all, keeps the scan, and records renewals (new dates and file)."""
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


def _apply(d, category, doc_type, holder, number, issue_date, expiry_date, remind_days, notes):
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
                    remind_days: int = Form(30), notes: str = Form(""), file: Optional[UploadFile] = File(None),
                    db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    d = models.CompanyDocument()
    _apply(d, category, doc_type, holder, number, issue_date, expiry_date, remind_days, notes)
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
                    remind_days: int = Form(30), notes: str = Form(""), file: Optional[UploadFile] = File(None),
                    renew: bool = Form(False), db: Session = Depends(get_db),
                    current: models.User = Depends(auth.require_admin)):
    """Edit, or renew (new number / dates / file: the old file is replaced)."""
    d = db.get(models.CompanyDocument, doc_id)
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    old_expiry = d.expiry_date
    _apply(d, category, doc_type, holder, number, issue_date, expiry_date, remind_days, notes)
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
