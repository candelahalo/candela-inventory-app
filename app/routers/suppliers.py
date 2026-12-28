"""Suppliers: contact, trading terms, bank details, and what the app holds for each
(orders and spend, products, documents).

Products and orders name their supplier as text; a supplier's products and orders
are the ones carrying its name (any case). Renaming a supplier renames it there too.
Costs, order values and bank details are for admins only.
"""
import os
import uuid
from datetime import date
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import auth, fx, models
from app.costing import goods_aed
from app.database import get_db
from app.utils import log_activity

router = APIRouter(prefix="/suppliers", tags=["Suppliers"])

DOC_DIR = Path("private_uploads/supplier_docs")
DOC_TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
             ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             ".xls": "application/vnd.ms-excel",
             ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
MAX = 20 * 1024 * 1024
FIELDS = ("contact_person", "email", "phone", "country", "website", "address", "brands",
          "currency", "payment_terms", "lead_time", "incoterm", "bank_name", "account_name", "iban", "swift", "notes")
BANK = ("bank_name", "account_name", "iban", "swift")
REGIONS = ("europe", "local", "china", "other")
EUROPE = {"united kingdom", "uk", "england", "scotland", "great britain", "ireland", "italy", "germany", "france",
          "spain", "portugal", "netherlands", "holland", "belgium", "luxembourg", "switzerland", "austria", "denmark",
          "sweden", "norway", "finland", "iceland", "poland", "czech republic", "czechia", "slovakia", "slovenia",
          "hungary", "croatia", "greece", "romania", "bulgaria", "estonia", "latvia", "lithuania", "malta", "cyprus",
          "monaco", "serbia"}
LOCAL = {"uae", "u.a.e", "u.a.e.", "united arab emirates", "dubai", "abu dhabi", "sharjah", "ajman",
         "ras al khaimah", "fujairah", "umm al quwain"}
CHINA = {"china", "prc", "p.r. china", "peoples republic of china", "people's republic of china", "hong kong"}


def region_for(country):
    """The region a country falls in: europe, local (UAE), china or other; None when no country."""
    c = (country or "").strip().lower()
    if not c:
        return None
    if c in LOCAL:
        return "local"
    if c in CHINA:
        return "china"
    if c in EUROPE:
        return "europe"
    return "other"


OPEN = ("ordered", "ready", "shipped", "arrived", "cleared")


def _is_admin(u):
    return u.role == "admin"


def _get(db, sid):
    s = db.get(models.Supplier, sid)
    if not s:
        raise HTTPException(status_code=404, detail="Supplier not found")
    return s


def _orders(db, name):
    return (db.query(models.PurchaseOrder)
            .filter(func.lower(func.trim(models.PurchaseOrder.supplier)) == name.strip().lower())
            .order_by(models.PurchaseOrder.id.desc()).all())


def _products(db, name):
    return (db.query(models.Product)
            .filter(func.lower(func.trim(models.Product.supplier)) == name.strip().lower())
            .order_by(models.Product.name).all())


def _summary(db, s, orders, rates, admin):
    year = date.today().year
    live = [o for o in orders if o.status != "cancelled"]
    out = {"orders": len(live), "open_orders": sum(1 for o in live if o.status in OPEN)}
    if admin:
        spend, missing = 0.0, 0
        for o in live:
            if o.status == "draft" or not o.order_date or o.order_date.year != year:
                continue
            v = goods_aed(o, rates)
            if v is None:
                missing += 1
            else:
                spend += v
        out.update({"spend_year": round(spend, 2), "spend_missing_rate": missing})
    last = max((o.order_date for o in live if o.order_date), default=None)
    out["last_order"] = last.isoformat() if last else None
    return out


def _out(s, admin, extra=None):
    d = {"id": s.id, "name": s.name, **{f: getattr(s, f) or "" for f in FIELDS if admin or f not in BANK},
         "region": s.region or "",
         "updated_at": s.updated_at.isoformat() if s.updated_at else None}
    return {**d, **(extra or {})}


@router.get("/")
def list_suppliers(db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    admin, rates = _is_admin(user), fx.rates(db)
    sups = db.query(models.Supplier).order_by(models.Supplier.name).all()
    # products per supplier name, in one query
    counts = dict(db.query(func.lower(func.trim(models.Product.supplier)), func.count(models.Product.id))
                  .group_by(func.lower(func.trim(models.Product.supplier))).all())
    out = []
    for s in sups:
        orders = _orders(db, s.name)
        out.append(_out(s, admin, {"products": counts.get(s.name.strip().lower(), 0), **_summary(db, s, orders, rates, admin)}))
    return out


@router.get("/regions")
def regions(user: models.User = Depends(auth.get_current_user)):
    """Countries per region, so the form can set the region as the country is typed."""
    return {"europe": sorted(EUROPE), "local": sorted(LOCAL), "china": sorted(CHINA)}


@router.get("/{sid}")
def get_supplier(sid: int, db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    admin, rates = _is_admin(user), fx.rates(db)
    s = _get(db, sid)
    orders = _orders(db, s.name)
    prods = _products(db, s.name)
    return _out(s, admin, {
        **_summary(db, s, orders, rates, admin),
        "products": len(prods),
        "order_list": [{"id": o.id, "po_number": o.po_number, "status": o.status,
                        "order_date": o.order_date.isoformat() if o.order_date else None,
                        "project_id": o.project_id, "project": o.project.name if o.project else None,
                        "currency": o.currency or "AED", **({"total": round(o.total, 2), "total_aed": (lambda v: round(v, 2) if v is not None else None)(goods_aed(o, rates))} if admin else {})}
                       for o in orders],
        "product_list": [{"id": p.id, "sku": p.sku, "name": p.name, "category": p.category, "brand": p.brand,
                          **({"cost_amount": p.cost_amount, "cost_currency": p.cost_currency, "cost_price": p.cost_price,
                              "selling_price": p.selling_price} if admin else {})} for p in prods],
        "documents": [{"id": d.id, "title": d.title or d.filename, "filename": d.filename, "uploaded_by": d.uploaded_by,
                       "uploaded_at": d.uploaded_at.isoformat() if d.uploaded_at else None} for d in s.documents],
    })


class SupplierIn(BaseModel):
    name: str
    contact_person: str = ""
    email: str = ""
    phone: str = ""
    country: str = ""
    region: str = ""
    website: str = ""
    address: str = ""
    brands: str = ""
    currency: str = ""
    payment_terms: str = ""
    lead_time: str = ""
    incoterm: str = ""
    bank_name: str = ""
    account_name: str = ""
    iban: str = ""
    swift: str = ""
    notes: str = ""
    rename_everywhere: bool = True


def _apply(db, s, p: SupplierIn, admin):
    name = p.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name the supplier")
    clash = db.query(models.Supplier).filter(func.lower(models.Supplier.name) == name.lower()).first()
    if clash and clash.id != s.id:
        raise HTTPException(status_code=400, detail=f"'{clash.name}' is already a supplier")
    cur = p.currency.strip().upper()
    if cur and len(cur) != 3:
        raise HTTPException(status_code=400, detail="Currency: a 3-letter code, e.g. EUR")
    lim = {"address": 1000, "brands": 1000, "notes": 4000, "currency": 3, "iban": 60, "swift": 20}
    for f in FIELDS:
        if f in BANK and not admin:
            continue  # only admins see or change bank details
        v = getattr(p, f).strip()
        setattr(s, f, (v.upper() if f in ("currency", "iban", "swift") else v)[:lim.get(f, 255)] or None)
    reg = p.region.strip().lower()
    s.region = reg if reg in REGIONS else region_for(s.country)
    return name


@router.post("/", status_code=201)
def create_supplier(payload: SupplierIn, db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    s = models.Supplier(name="")
    s.name = _apply(db, s, payload, _is_admin(user))[:255]
    db.add(s)
    log_activity(db, user.username, "supplier", None, s.name, "created")
    db.commit()
    return get_supplier(s.id, db, user)


@router.put("/{sid}")
def update_supplier(sid: int, payload: SupplierIn, db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    s = _get(db, sid)
    old = s.name
    new = _apply(db, s, payload, _is_admin(user))[:255]
    renamed = 0
    if new != old:
        s.name = new
        if payload.rename_everywhere:  # products and orders carry the name as text
            for p in _products(db, old):
                p.supplier = new
                renamed += 1
            for o in _orders(db, old):
                o.supplier = new
                renamed += 1
    log_activity(db, user.username, "supplier", s.id, s.name, "updated",
                 f"renamed from {old}" + (f" on {renamed} products/orders" if renamed else "") if new != old else "")
    db.commit()
    return get_supplier(s.id, db, user)


@router.delete("/{sid}", status_code=204)
def delete_supplier(sid: int, db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail="Only an admin can delete a supplier")
    s = _get(db, sid)
    for d in s.documents:
        try:
            os.remove(d.file_path)
        except OSError:
            pass
    log_activity(db, user.username, "supplier", s.id, s.name, "deleted", "products and orders keep the name")
    db.delete(s)
    db.commit()


# ---- documents: price lists, catalogues, agreements ----

@router.post("/{sid}/documents", status_code=201)
def upload_document(sid: int, file: UploadFile = File(...), title: str = Form(""), db: Session = Depends(get_db),
                    user: models.User = Depends(auth.get_current_user)):
    s = _get(db, sid)
    name = os.path.basename(file.filename or "document.pdf").strip() or "document.pdf"
    ext = os.path.splitext(name)[1].lower()
    if ext not in DOC_TYPES:
        raise HTTPException(status_code=400, detail="Attach a PDF, Excel, Word, JPG or PNG file")
    data = file.file.read(MAX + 1)
    if len(data) > MAX:
        raise HTTPException(status_code=413, detail="That file is over 20 MB")
    DOC_DIR.mkdir(parents=True, exist_ok=True)
    path = DOC_DIR / f"{uuid.uuid4().hex}{ext}"
    path.write_bytes(data)
    d = models.SupplierDocument(supplier_id=s.id, title=title.strip()[:255] or None, filename=name[:255],
                                file_path=str(path), uploaded_by=user.username)
    db.add(d)
    log_activity(db, user.username, "supplier", s.id, s.name, "document added", d.title or name)
    db.commit()
    return {"id": d.id}


@router.delete("/{sid}/documents/{did}", status_code=204)
def delete_document(sid: int, did: int, db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    d = db.get(models.SupplierDocument, did)
    if not d or d.supplier_id != sid:
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        os.remove(d.file_path)
    except OSError:
        pass
    log_activity(db, user.username, "supplier", sid, d.supplier.name, "document removed", d.title or d.filename)
    db.delete(d)
    db.commit()


@router.get("/{sid}/documents/{did}/file")
def document_file(sid: int, did: int, token: str = Query(...), db: Session = Depends(get_db)):
    auth.get_download_user_from_token(token, db)
    d = db.get(models.SupplierDocument, did)
    if not d or d.supplier_id != sid or not os.path.exists(d.file_path):
        raise HTTPException(status_code=404, detail="File not found")
    ext = os.path.splitext(d.filename)[1].lower()
    inline = ext in (".pdf", ".jpg", ".jpeg", ".png")
    return FileResponse(d.file_path, media_type=DOC_TYPES.get(ext, "application/octet-stream"), filename=d.filename,
                        content_disposition_type="inline" if inline else "attachment")
