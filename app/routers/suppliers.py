"""Suppliers: contact, trading terms, bank details, and what the app holds for each
(orders and spend, products, documents).

Products and orders name their supplier as text; a supplier's products and orders
are the ones carrying its name (any case). Renaming a supplier renames it there too.
Costs, order values and bank details are for admins only.
"""
import os
import re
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
FIELDS = ("contact_person", "email", "phone", "country", "website", "address", "brands", "items", "trn",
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


# cargo, shipping, courier and forwarder companies: listed on the Shipments page, not Suppliers
LOGISTICS_WORDS = re.compile(r"cargo|shipping|logistic|courier|freight|forwarder|forwarding|clearing|maritime|\bdhl\b"
                             r"|aramex|fedex|\bups\b|porter|movers", re.I)


OWN_BRAND = "halo"  # our brand: products made by suppliers (Cevon…) and sold as HALO


def halo_family(series, name):
    """The HALO product family: the series when set (CHERUB), else the name's first word (VOID, KRILL, TERRA)."""
    if (series or "").strip():
        return series.strip().upper()
    words = re.sub(r"[^A-Za-z0-9 ]+", " ", name or "").upper().split()
    if not words:
        return None
    if words[0] == "I" and len(words) > 1 and words[1] == "LINE":
        return "I LINE"
    return words[0]


def kind_for(name):
    return "logistics" if LOGISTICS_WORDS.search(name or "") else "goods"


def _kind(s):
    return "logistics" if s.kind == "logistics" else "goods"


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


def _names(s):
    """The names a supplier goes by on products, orders and shipments: full name, and short name if set."""
    return [n for n in (s.name, s.short_name) if (n or "").strip()]


def _low(names):
    return [n.strip().lower() for n in ([names] if isinstance(names, str) else names) if (n or "").strip()] or [""]


def _orders(db, names):
    return (db.query(models.PurchaseOrder)
            .filter(func.lower(func.trim(models.PurchaseOrder.supplier)).in_(_low(names)))
            .order_by(models.PurchaseOrder.id.desc()).all())


def _products(db, names):
    return (db.query(models.Product)
            .filter(func.lower(func.trim(models.Product.supplier)).in_(_low(names)))
            .order_by(models.Product.name).all())


def _shipments(db, names):
    return (db.query(models.Shipment)
            .filter(func.lower(func.trim(models.Shipment.forwarder)).in_(_low(names)))
            .order_by(models.Shipment.id.desc()).all())


def _ship_date(sh):
    return sh.dispatch_date or sh.arrived_date or sh.created_at


def _logistics_summary(ships, admin):
    """Shipments a forwarder carried; for admins, freight + customs + clearance entered this year."""
    year = date.today().year
    open_ = sum(1 for sh in ships if not sh.cleared_date)
    out = {"shipments": len(ships), "open_shipments": open_}
    last = max((_ship_date(sh) for sh in ships if _ship_date(sh)), default=None)
    out["last_shipment"] = last.isoformat() if last else None
    if admin:
        this = [sh for sh in ships if _ship_date(sh) and _ship_date(sh).year == year]
        out["freight_year"] = round(sum(sh.freight_cost or 0 for sh in this), 2)
        out["customs_year"] = round(sum((sh.customs_cost or 0) + (sh.clearance_cost or 0) for sh in this), 2)
        out["paid_year"] = round(out["freight_year"] + out["customs_year"], 2)
    return out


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
         "region": s.region or "", "kind": _kind(s), "short_name": s.short_name or "", "active": s.active is not False,
         "updated_at": s.updated_at.isoformat() if s.updated_at else None}
    return {**d, **(extra or {})}


@router.get("/")
def list_suppliers(kind: str = Query("goods"), db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    """Suppliers of goods (default), or kind=logistics: forwarders, couriers, cargo (for the Shipments page)."""
    admin, rates = _is_admin(user), fx.rates(db)
    q = db.query(models.Supplier).order_by(models.Supplier.name)
    if kind == "logistics":
        return [_out(s, admin, _logistics_summary(_shipments(db, _names(s)), admin))
                for s in q.filter(models.Supplier.kind == "logistics").all()]
    sups = q.filter((models.Supplier.kind.is_(None)) | (models.Supplier.kind != "logistics")).all()
    # products per supplier name, with their brands and categories, in one query
    counts, made = {}, {}
    for sup, brand, cat, series, pname in db.query(
            func.lower(func.trim(models.Product.supplier)), models.Product.brand, models.Product.category,
            models.Product.series, models.Product.name).filter(models.Product.supplier.isnot(None)).all():
        counts[sup] = counts.get(sup, 0) + 1
        m = made.setdefault(sup, {"brands": {}, "cats": {}, "fams": set()})
        if (brand or "").strip().lower() == OWN_BRAND:
            fam = halo_family(series, pname)
            if fam:
                m["fams"].add(fam)
        if (brand or "").strip():
            m["brands"].setdefault(brand.strip().lower(), brand.strip())
        if (cat or "").strip():
            m["cats"].setdefault(cat.strip().lower(), cat.strip())
    out = []
    for s in sups:
        keys = _low(_names(s))
        brands, cats, fams = {}, {}, set()
        for k in keys:
            m = made.get(k, {"brands": {}, "cats": {}, "fams": set()})
            brands.update(m["brands"])
            cats.update(m["cats"])
            fams |= m["fams"]
        orders = _orders(db, _names(s))
        out.append(_out(s, admin, {"products": sum(counts.get(k, 0) for k in set(keys)), "product_brands": sorted(brands.values()),
                                   "halo_families": sorted(fams),
                                   "product_categories": sorted(cats.values()), **_summary(db, s, orders, rates, admin)}))
    return out


@router.get("/regions")
def regions(user: models.User = Depends(auth.get_current_user)):
    """Countries per region, so the form can set the region as the country is typed."""
    return {"europe": sorted(EUROPE), "local": sorted(LOCAL), "china": sorted(CHINA)}

# ---- mark several active / inactive ----

class ActiveIn(BaseModel):
    ids: list[int]
    active: bool


@router.post("/set-active")
def set_active(payload: ActiveIn, db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    n = 0
    for s in db.query(models.Supplier).filter(models.Supplier.id.in_(payload.ids or [0])).all():
        if (s.active is not False) != payload.active:
            s.active = payload.active
            log_activity(db, user.username, "supplier", s.id, s.name, "marked active" if payload.active else "marked inactive")
            n += 1
    db.commit()
    return {"changed": n}


# ---- delete several at once ----

class IdsIn(BaseModel):
    ids: list[int]


@router.post("/delete-many")
def delete_many(payload: IdsIn, db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    files, n = [], 0
    for s in db.query(models.Supplier).filter(models.Supplier.id.in_(payload.ids or [0])).all():
        files += _delete(db, s, user)
        n += 1
    db.commit()
    _remove_files(files)
    return {"deleted": n}


# ---- import the vendor list exported from Zoho (Books / Inventory): preview, then save ----

IMPORT_FIELDS = ("contact_person", "email", "phone", "country", "address", "currency", "payment_terms", "trn", "website")
COUNTRY_FIX = {"u.a.e": "United Arab Emirates", "u.a.e.": "United Arab Emirates", "uae": "United Arab Emirates",
               "u.s.a": "USA", "u.s.a.": "USA", "united states": "USA", "uk": "United Kingdom", "u.k": "United Kingdom"}
SUPPLY_FIX = {"DU": "United Arab Emirates", "AZ": "United Arab Emirates", "SH": "United Arab Emirates",
              "AJ": "United Arab Emirates", "RA": "United Arab Emirates", "FU": "United Arab Emirates",
              "UM": "United Arab Emirates", "KW": "Kuwait", "SA": "Saudi Arabia", "OM": "Oman", "QA": "Qatar", "BH": "Bahrain"}
LEGAL = {"llc", "l l c", "fzco", "fze", "fzc", "fz", "co", "ltd", "limited", "trading", "tr", "est", "srl", "spa",
         "gmbh", "bv", "inc", "pte", "company", "the"}


def _key(name):
    """A supplier name for matching: lower case, letters and digits, without LLC / FZCO / Trading and the like."""
    import re
    words = re.sub(r"[^a-z0-9]+", " ", (name or "").lower().replace("l.l.c", "llc")).split()
    core = [w for w in words if w not in LEGAL]
    return " ".join(core or words)


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _read_rows(data: bytes, filename: str):
    import csv
    import io
    if filename.lower().endswith(".csv"):
        text = data.decode("utf-8-sig", errors="replace")
        rows = list(csv.reader(io.StringIO(text)))
    else:
        import openpyxl
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise HTTPException(status_code=400, detail="Could not read the file. Export the vendors from Zoho as XLSX or CSV.")
        rows = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    if not rows:
        raise HTTPException(status_code=400, detail="The file is empty")
    head = [_cell(h).lower() for h in rows[0]]
    return [{head[i]: _cell(v) for i, v in enumerate(r) if i < len(head) and head[i]} for r in rows[1:]]


def _vendor(r):
    """One Zoho vendor row as supplier fields."""
    g = lambda *ks: next((r[k] for k in ks if r.get(k)), "")
    name = g("display name", "company name", "contact name", "vendor name", "name")
    contact = " ".join(x for x in (g("first name"), g("last name")) if x)
    cur = g("currency code", "currency").upper()[:3]
    country = g("billing country", "shipping country", "country")
    country = COUNTRY_FIX.get(country.lower(), country)
    if not country:
        country = SUPPLY_FIX.get(g("source of supply").upper(), "")
    if not country and cur == "AED":
        country = "United Arab Emirates"  # no country in Zoho, paid in dirhams: a local supplier
    terms = g("payment terms label", "payment terms")
    if terms.lower() == "due on receipt":
        terms = "Due on receipt"
    address = g("billing address", "shipping address")
    extra = [g("billing city"), g("billing state"), g("billing code")]
    address = ", ".join(x for x in [address.replace("\n", ", ").strip(", ")] + extra if x)
    return {
        "zoho_id": g("contact id"), "name": name[:255],
        "contact_person": contact, "email": g("emailid", "email", "email id"),
        "phone": g("mobilephone", "phone", "mobile phone", "work phone"),
        "country": country, "address": address[:1000], "currency": cur if len(cur) == 3 else "",
        "payment_terms": terms, "trn": g("tax registration number", "trn", "vat registration number")[:30],
        "website": g("website"), "status": g("status"), "kind": kind_for(name),
    }


def _import_plan(db, data, filename):
    rows = [v for v in (_vendor(r) for r in _read_rows(data, filename)) if v["name"]]
    if not rows:
        raise HTTPException(status_code=400, detail="No vendor names found. Is this the vendor export from Zoho?")
    sups = db.query(models.Supplier).all()
    by_zoho = {s.zoho_id: s for s in sups if s.zoho_id}
    by_key = {}
    for s in sups:
        by_key.setdefault(_key(s.name), s)
    seen, out = {}, []
    for i, v in enumerate(rows):
        k = _key(v["name"])
        s = by_zoho.get(v["zoho_id"]) or by_key.get(k)
        fills = [f for f in IMPORT_FIELDS if v[f] and s is not None and not getattr(s, f)]
        if k in seen:
            action = "duplicate"
        elif s is None:
            action = "new"
        else:
            action = "update" if fills or (v["zoho_id"] and not s.zoho_id) else "same"
        seen.setdefault(k, i)
        out.append({**v, "row": i, "action": action, "fills": fills,
                    "match": {"id": s.id, "name": s.name} if s is not None else None,
                    "region": region_for(v["country"]) or ""})
    return out


@router.post("/import/preview")
async def import_preview(file: UploadFile = File(...), db: Session = Depends(get_db),
                         user: models.User = Depends(auth.get_current_user)):
    data = await file.read()
    if len(data) > MAX:
        raise HTTPException(status_code=400, detail="File too big (20 MB max)")
    plan = _import_plan(db, data, file.filename or "")
    return {"rows": plan, "count": {a: sum(1 for r in plan if r["action"] == a) for a in ("new", "update", "same", "duplicate")}}


@router.post("/import/save")
async def import_save(file: UploadFile = File(...), rows: str = Form(...), db: Session = Depends(get_db),
                      user: models.User = Depends(auth.get_current_user)):
    """Saves the ticked rows (their numbers in `rows`, comma separated). New suppliers are added;
    a supplier already in the app only gets its empty fields filled."""
    data = await file.read()
    if len(data) > MAX:
        raise HTTPException(status_code=400, detail="File too big (20 MB max)")
    want = {int(x) for x in rows.split(",") if x.strip().isdigit()}
    added = updated = 0
    made = {}
    for v in _import_plan(db, data, file.filename or ""):
        if v["row"] not in want or v["action"] in ("same", "duplicate"):
            continue
        if v["action"] == "new":
            k = _key(v["name"])
            if k in made:
                continue
            s = models.Supplier(name=v["name"], zoho_id=v["zoho_id"] or None, region=v["region"] or None, kind=v["kind"],
                                **{f: (v[f] or None) for f in IMPORT_FIELDS})
            db.add(s)
            made[k] = s
            added += 1
        else:
            s = db.get(models.Supplier, v["match"]["id"])
            for f in v["fills"]:
                setattr(s, f, v[f])
            if v["zoho_id"] and not s.zoho_id:
                s.zoho_id = v["zoho_id"]
            if not s.region:
                s.region = region_for(s.country)
            updated += 1
    db.flush()
    log_activity(db, user.username, "supplier", None, "Zoho import", "imported", f"{added} added, {updated} updated")
    db.commit()
    return {"added": added, "updated": updated}


@router.get("/{sid}")
def get_supplier(sid: int, db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    admin, rates = _is_admin(user), fx.rates(db)
    s = _get(db, sid)
    docs = [{"id": d.id, "title": d.title or d.filename, "filename": d.filename, "uploaded_by": d.uploaded_by,
             "uploaded_at": d.uploaded_at.isoformat() if d.uploaded_at else None} for d in s.documents]
    if _kind(s) == "logistics":
        ships = _shipments(db, _names(s))
        return _out(s, admin, {
            **_logistics_summary(ships, admin), "documents": docs,
            "shipment_list": [{"id": sh.id, "shipment_number": sh.shipment_number, "tracking_no": sh.tracking_no,
                               "dispatch_date": sh.dispatch_date.isoformat() if sh.dispatch_date else None,
                               "expected_date": sh.expected_date.isoformat() if sh.expected_date else None,
                               "arrived_date": sh.arrived_date.isoformat() if sh.arrived_date else None,
                               "cleared_date": sh.cleared_date.isoformat() if sh.cleared_date else None,
                               "orders": [o.po_number for o in sh.orders],
                               **({"freight": sh.freight_cost, "customs": sh.customs_cost, "clearance": sh.clearance_cost} if admin else {})}
                              for sh in ships],
        })
    orders = _orders(db, _names(s))
    prods = _products(db, _names(s))
    uniq = lambda vals: sorted({(v or "").strip().lower(): (v or "").strip() for v in vals if (v or "").strip()}.values())  # noqa: E731
    return _out(s, admin, {
        "product_brands": uniq(p.brand for p in prods), "product_categories": uniq(p.category for p in prods),
        "halo_families": sorted({f for f in (halo_family(p.series, p.name) for p in prods
                                             if (p.brand or "").strip().lower() == OWN_BRAND) if f}),
        **_summary(db, s, orders, rates, admin),
        "products": len(prods),
        "order_list": [{"id": o.id, "po_number": o.po_number, "status": o.status,
                        "order_date": o.order_date.isoformat() if o.order_date else None,
                        "project_id": o.project_id, "project": o.project.name if o.project else None,
                        "currency": o.currency or "AED", **({"total": round(o.total, 2), "total_aed": (lambda v: round(v, 2) if v is not None else None)(goods_aed(o, rates))} if admin else {})}
                       for o in orders],
        "product_list": [{"id": p.id, "sku": p.sku, "name": p.name, "category": p.category, "brand": p.brand, "factory_ref": p.factory_ref,
                          **({"cost_amount": p.cost_amount, "cost_currency": p.cost_currency, "cost_price": p.cost_price,
                              "selling_price": p.selling_price} if admin else {})} for p in prods],
        "documents": docs,
    })


class SupplierIn(BaseModel):
    name: str
    contact_person: str = ""
    email: str = ""
    phone: str = ""
    country: str = ""
    region: str = ""
    trn: str = ""
    short_name: str = ""
    items: str = ""
    active: Optional[bool] = None
    kind: str = ""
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
    lim = {"address": 1000, "brands": 1000, "items": 1000, "notes": 4000, "currency": 3, "iban": 60, "swift": 20, "trn": 30}
    for f in FIELDS:
        if f in BANK and not admin:
            continue  # only admins see or change bank details
        v = getattr(p, f).strip()
        setattr(s, f, (v.upper() if f in ("currency", "iban", "swift", "trn") else v)[:lim.get(f, 255)] or None)
    short = " ".join(p.short_name.split()).upper()[:60]
    if short:
        clash = db.query(models.Supplier).filter(func.lower(models.Supplier.short_name) == short.lower()).first()
        if clash and clash.id != s.id:
            raise HTTPException(status_code=400, detail=f"Short name {short} is already used by {clash.name}")
    s.short_name = short or None
    if p.active is not None:
        s.active = p.active
    if p.kind in ("goods", "logistics"):
        s.kind = p.kind
    elif not s.kind:
        s.kind = kind_for(name)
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
        if payload.rename_everywhere and _kind(s) == "logistics":  # shipments and orders name their forwarder as text
            for sh in _shipments(db, old):
                sh.forwarder = new
                renamed += 1
            for o in db.query(models.PurchaseOrder).filter(func.lower(func.trim(models.PurchaseOrder.forwarder)) == old.strip().lower()):
                o.forwarder = new
                renamed += 1
        elif payload.rename_everywhere:  # products and orders carry the name as text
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


def _delete(db, s, user):
    files = [d.file_path for d in s.documents]
    log_activity(db, user.username, "supplier", s.id, s.name, "deleted", "products and orders keep the name")
    db.delete(s)
    return files


def _remove_files(files):
    for f in files:
        try:
            os.remove(f)
        except OSError:
            pass


@router.delete("/{sid}", status_code=204)
def delete_supplier(sid: int, db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    files = _delete(db, _get(db, sid), user)
    db.commit()
    _remove_files(files)  # only once the delete is saved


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
