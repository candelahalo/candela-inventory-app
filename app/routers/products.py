from typing import List, Optional
import re
from pydantic import BaseModel
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session

from app.database import get_db
from app import series as series_opts
from app import models, schemas
from app.utils import save_product_image, log_activity
from app import auth
from app import product_removal
from app import fx
from app import naming


def _standardise(db, data, current_id=None):
    """Name in the shared pattern; SKU made from it when left empty."""
    data["name"] = naming.standard_name(data.get("name"), data.get("brand"), data.get("category"))
    if data.get("segment") not in ("retail", "residential", "both"):
        data["segment"] = None
    if not (data.get("sku") or "").strip():
        sku = base = naming.standard_sku(data["name"], data.get("brand"), data.get("category"))
        i = 2
        while db.query(models.Product).filter(models.Product.sku == sku, models.Product.id != (current_id or 0)).first():
            sku = f"{base[:60]}-{i}"
            i += 1
        data["sku"] = sku
    else:
        data["sku"] = data["sku"].strip().upper()
    if "series" in data:
        data["series"] = " ".join((data.get("series") or "").split()).upper()[:120] or None
        data["variant"] = " ".join((data.get("variant") or "").split()).upper()[:40] or None
        if not data["series"]:
            data["variant"] = None
    if "options" in data:
        data["options"] = series_opts.clean(data.get("options"))
    return data

router = APIRouter(prefix="/products", tags=["Products"],
                   dependencies=[Depends(auth.get_current_user)])


@router.get("/", response_model=List[schemas.ProductOut])
def list_products(
    category: Optional[str] = None,
    active_only: bool = True,
    db: Session = Depends(get_db),
):
    q = db.query(models.Product)
    if category:
        q = q.filter(models.Product.category == category)
    if active_only:
        q = q.filter(models.Product.is_active == True)  # noqa: E712
    return q.order_by(models.Product.name).all()


@router.post("/", response_model=schemas.ProductOut, status_code=201)
def create_product(payload: schemas.ProductCreate, db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    data = _standardise(db, payload.model_dump())
    existing = db.query(models.Product).filter(models.Product.sku == data["sku"]).first()
    if existing:
        raise HTTPException(status_code=400, detail="SKU already exists")
    _no_twin(db, data)
    product = models.Product(**data)
    fx.apply_cost(product, fx.rates(db))
    db.add(product)
    db.flush()
    log_activity(db, current.username, "product", product.id, f"{product.sku} — {product.name}", "created")
    db.commit()
    db.refresh(product)
    return product


def _no_twin(db, data, own_id=None):
    """The same item can't be there twice: same name and brand as another product."""
    from sqlalchemy import func
    q = db.query(models.Product).filter(func.upper(models.Product.name) == (data.get("name") or "").upper(),
                                        func.upper(func.coalesce(models.Product.brand, "")) == (data.get("brand") or "").upper())
    if own_id:
        q = q.filter(models.Product.id != own_id)
    twin = q.first()
    if twin:
        raise HTTPException(status_code=400, detail=f"{twin.name} is already a product ({twin.sku}). Use that one; "
                                                    "CCT, finish and beam are picked on the quote.")


@router.get("/duplicates")
def find_duplicates(name: str = "", brand: Optional[str] = None, category: Optional[str] = None,
                    spec: Optional[str] = None, exclude_id: Optional[int] = None, db: Session = Depends(get_db)):
    """Products that look like the one about to be saved: the same name (as it
    will be saved) and brand, or the same supplier code ("Code: A 714") and brand."""
    std = naming.standard_name(name, brand, category) if name.strip() else ""
    m = re.search(r"^\s*code\s*:\s*(.+)$", spec or "", re.I | re.M)
    code = " ".join(m.group(1).split()).upper() if m else ""
    b = (brand or "").strip().upper()
    out = []
    for p in db.query(models.Product).all():
        if exclude_id and p.id == exclude_id:
            continue
        if (p.brand or "").strip().upper() != b:
            continue
        why = None
        if std and p.name.upper() == std.upper():
            why = "same name"
        elif code:
            pm = re.search(r"^\s*code\s*:\s*(.+)$", p.spec_summary or "", re.I | re.M)
            if pm and " ".join(pm.group(1).split()).upper() == code:
                why = "same code " + code
        if why:
            out.append({"id": p.id, "sku": p.sku, "name": p.name, "why": why})
    return out


# ---- Kits: a product made of parts (HALO KRILL M = trimless frame + CPM 60 module) ----

def _on_hand(db, pid):
    from sqlalchemy import case, func
    q = db.query(func.coalesce(func.sum(case((models.StockMovement.movement_type == models.MovementType.out,
                                              -models.StockMovement.quantity), else_=models.StockMovement.quantity)), 0))
    return float(q.filter(models.StockMovement.product_id == pid).scalar() or 0)


def kit_info(db, p, admin=True):
    import math
    parts = db.query(models.ProductPart).filter(models.ProductPart.kit_id == p.id).order_by(models.ProductPart.id).all()
    rows, cost, can = [], 0.0, None
    for pp in parts:
        part = pp.part
        stock = _on_hand(db, part.id)
        rows.append({"part_id": part.id, "sku": part.sku, "name": part.name, "factory_ref": part.factory_ref or "",
                     "supplier": part.supplier or "", "qty": pp.qty, "stock": stock,
                     **({"cost_price": part.cost_price or 0.0} if admin else {})})
        cost += (part.cost_price or 0.0) * pp.qty
        n = math.floor(stock / pp.qty) if pp.qty else 0
        can = n if can is None else min(can, n)
    used = [{"id": k.id, "sku": k.sku, "name": k.name} for k in
            db.query(models.Product).join(models.ProductPart, models.ProductPart.kit_id == models.Product.id)
            .filter(models.ProductPart.part_id == p.id).order_by(models.Product.name).all()]
    return {"parts": rows, "used_in": used, "can_make": max(can, 0) if can is not None else None,
            **({"parts_cost": round(cost, 2)} if admin else {})}


@router.get("/{product_id}/kit")
def get_kit(product_id: int, db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    p = db.query(models.Product).get(product_id)
    if not p:
        raise HTTPException(status_code=404, detail="Product not found")
    return kit_info(db, p, current.role == "admin")


class KitPartIn(BaseModel):
    part_id: int
    qty: float = 1


class KitIn(BaseModel):
    parts: List[KitPartIn]
    use_parts_cost: bool = False  # the kit's cost = the parts' landed costs added up


@router.put("/{product_id}/kit")
def save_kit(product_id: int, payload: KitIn, db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    p = db.query(models.Product).get(product_id)
    if not p:
        raise HTTPException(status_code=404, detail="Product not found")
    if payload.parts and db.query(models.ProductPart).filter(models.ProductPart.part_id == p.id).count():
        raise HTTPException(status_code=400, detail=f"{p.name} is itself a part of a kit, so it can't have parts")
    seen = set()
    for it in payload.parts:
        part = db.query(models.Product).get(it.part_id)
        if not part or part.id == p.id:
            raise HTTPException(status_code=400, detail="Pick a part other than the product itself")
        if part.id in seen:
            raise HTTPException(status_code=400, detail=f"{part.name} is in the list twice")
        if db.query(models.ProductPart).filter(models.ProductPart.kit_id == part.id).count():
            raise HTTPException(status_code=400, detail=f"{part.name} is a kit itself; a part can't have parts")
        if not (0 < it.qty <= 1000):
            raise HTTPException(status_code=400, detail=f"{part.name}: quantity must be more than 0")
        seen.add(part.id)
    db.query(models.ProductPart).filter(models.ProductPart.kit_id == p.id).delete(synchronize_session=False)
    for it in payload.parts:
        db.add(models.ProductPart(kit_id=p.id, part_id=it.part_id, qty=it.qty))
    db.flush()
    info = kit_info(db, p)
    if payload.use_parts_cost and current.role == "admin" and payload.parts:
        p.cost_currency, p.cost_amount, p.landed_pct, p.cost_price = "AED", info["parts_cost"], 0.0, info["parts_cost"]
    log_activity(db, current.username, "product", p.id, f"{p.sku} — {p.name}", "updated",
                 "parts: " + ", ".join(f"{r['qty']:g} × {r['name']}" for r in info["parts"]) if info["parts"] else "parts removed")
    db.commit()
    return kit_info(db, p, current.role == "admin")


# ---- Retail / residential / both (lighting) ----

SEGMENTS = ("retail", "residential", "both")


class SegmentIn(BaseModel):
    ids: List[int]
    segment: Optional[str] = None


@router.post("/set-segment")
def set_segment(payload: SegmentIn, db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    seg = payload.segment if payload.segment in SEGMENTS else None
    n = 0
    for p in db.query(models.Product).filter(models.Product.id.in_(payload.ids or [0])).all():
        p.segment = seg
        n += 1
    log_activity(db, current.username, "product", None, f"{n} products", "updated", f"used for: {seg or 'not set'}")
    db.commit()
    return {"changed": n, "merged": merged}


# ---- Name tidy-up: one pattern, FAMILY + SIZE + VERSION + WATTAGE (see app/name_tidy.py) ----

@router.get("/tidy-names")
def tidy_names_preview(db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    """What would change: name and category per light fitting. Nothing is saved."""
    from app import name_tidy
    rows = []
    taken = {sku for (sku,) in db.query(models.Product.sku).all()}
    for p in db.query(models.Product).filter(models.Product.is_active.is_(True)).order_by(models.Product.name).all():
        s = name_tidy.suggest(p)
        if not s:
            continue
        new, cat, notes = s
        sku = _free_sku(naming.standard_sku(new, p.brand, cat), p.sku, taken)
        if new == (p.name or "").upper() and cat == (p.category or "") and sku == p.sku:
            continue
        if sku != p.sku:
            taken.add(sku)
            notes = notes + ["SKU in the same pattern"]
        rows.append({"id": p.id, "sku": p.sku, "new_sku": sku, "brand": p.brand or "", "series": p.series or "", "variant": p.variant or "",
                     "name": p.name, "category": p.category or "", "new_name": new, "new_category": cat, "notes": notes})
    # two products ending up with the same name differ only by CCT / finish: flag them
    seen = {}
    for p in db.query(models.Product).filter(models.Product.is_active.is_(True)).all():
        seen.setdefault(((p.brand or "").upper(), (p.name or "").upper()), []).append(p.id)
    from app import product_merge
    by = {}
    for r in rows:
        by.setdefault((r["brand"].upper(), r["new_name"]), []).append(r["id"])
    in_rows = {r["id"] for r in rows}
    # a product that already has the name joins the group, so it can be the one kept
    for k, ids in list(by.items()):
        for pid in seen.get(k, []):
            if pid not in in_rows:
                p = db.query(models.Product).get(pid)
                rows.append({"id": p.id, "sku": p.sku, "new_sku": p.sku, "brand": p.brand or "", "series": p.series or "",
                             "variant": p.variant or "", "name": p.name, "category": p.category or "", "new_name": p.name.upper(),
                             "new_category": p.category or "", "notes": ["already this name"]})
                in_rows.add(pid)
                ids.append(pid)
    for r in rows:
        k = (r["brand"].upper(), r["new_name"])
        group = sorted(set(by.get(k, [r["id"]])))
        r["same_as"] = len(group) - 1
        r["group"] = f"{k[0]}|{k[1]}" if len(group) > 1 else ""
        r["used"] = product_merge.usage(db, r["id"]) if len(group) > 1 else 0
    rows.sort(key=lambda r: (r["new_name"], r["brand"], r["id"]))
    return rows


def _free_sku(want, own, taken):
    """want, or want-2, -3 … when another product has it (its own SKU is fine)."""
    if want == own or want not in taken:
        return want
    n = 2
    while f"{want[:60]}-{n}" in taken and f"{want[:60]}-{n}" != own:
        n += 1
    return f"{want[:60]}-{n}"


class TidyIn(BaseModel):
    items: List[dict]  # [{id, name, category, sku}]
    merges: List[dict] = []  # [{keep: id, merge: [ids]}]: the same item entered twice


@router.post("/tidy-names")
def tidy_names_apply(payload: TidyIn, db: Session = Depends(get_db), current: models.User = Depends(auth.require_admin)):
    from app.categories import PRODUCT_CATEGORIES
    from app import product_merge
    merged, gone = 0, set()
    for m in payload.merges:
        keep = db.query(models.Product).get(int(m.get("keep") or 0))
        others = [o for o in (db.query(models.Product).get(int(i)) for i in m.get("merge") or []) if o and keep and o.id != keep.id]
        if keep and others:
            product_merge.merge(db, keep, others, current.username)
            merged += len(others)
            gone |= {o.id for o in others}
    n = 0
    for it in payload.items:
        if int(it.get("id") or 0) in gone:
            continue
        p = db.query(models.Product).get(int(it.get("id") or 0))
        name = " ".join(str(it.get("name") or "").upper().split())[:255]
        cat = str(it.get("category") or "")
        if not p or not name:
            continue
        old, old_sku = p.name, p.sku
        p.name = name
        if cat in PRODUCT_CATEGORIES:
            p.category = cat
        sku = re.sub(r"[^A-Z0-9-]+", "-", str(it.get("sku") or "").upper()).strip("-")[:64]
        if sku and sku != p.sku:
            clash = db.query(models.Product).filter(models.Product.sku == sku, models.Product.id != p.id).first()
            if clash:
                raise HTTPException(status_code=400, detail=f"SKU {sku} is already used by {clash.name}")
            p.sku = sku
        log_activity(db, current.username, "product", p.id, f"{p.sku} — {p.name}", "renamed",
                     f"tidy-up: was {old_sku} — {old}")
        n += 1
    db.commit()
    return {"changed": n}


@router.get("/{product_id}", response_model=schemas.ProductOut)
def get_product(product_id: int, db: Session = Depends(get_db)):
    product = db.query(models.Product).get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product


@router.put("/{product_id}", response_model=schemas.ProductOut)
def update_product(product_id: int, payload: schemas.ProductCreate, db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    product = db.query(models.Product).get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    data = payload.model_dump()
    data["brand"] = data.get("brand")
    data = _standardise(db, data, current_id=product_id)
    clash = db.query(models.Product).filter(models.Product.sku == data["sku"], models.Product.id != product_id).first()
    if clash:
        raise HTTPException(status_code=400, detail="SKU already used by " + clash.name)
    if (data.get("name") or "").upper() != (product.name or "").upper():
        _no_twin(db, data, product_id)
    for key in ("product_type", "description", "features", "series", "variant", "options", "factory_ref", "segment"):
        if key not in payload.model_fields_set:
            data.pop(key)  # not sent (no longer / not on that form): keep what's stored
    for key, value in data.items():
        setattr(product, key, value)
    fx.apply_cost(product, fx.rates(db))
    log_activity(db, current.username, "product", product.id, f"{product.sku} — {product.name}", "updated")
    db.commit()
    db.refresh(product)
    return product


DATASHEET_MODES = ("halo", "supplier", "none")


@router.put("/{product_id}/datasheet-mode")
def set_datasheet_mode(product_id: int, mode: str, db: Session = Depends(get_db),
                       current: models.User = Depends(auth.get_current_user)):
    """Uploaded PDF (supplier) / HALO made automatically (halo) / Not needed (none)."""
    if mode not in DATASHEET_MODES:
        raise HTTPException(status_code=400, detail="Choose halo, supplier or none")
    product = db.query(models.Product).get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    product.datasheet_mode = mode
    product.no_datasheet = mode == "none"
    log_activity(db, current.username, "product", product.id, f"{product.sku} — {product.name}", "updated",
                 {"halo": "datasheet: HALO (automatic)", "supplier": "datasheet: uploaded PDF",
                  "none": "datasheet: not needed"}[mode])
    db.commit()
    return {"datasheet_mode": product.datasheet_mode}


@router.post("/from-datasheet")
def read_datasheet(file: UploadFile = File(...), kind: str = "light"):
    """Read a datasheet PDF to fill the new-product form: model, brand,
    category, spec rows, the versions it lists and its main photo. Nothing is
    saved here - the form is saved as usual, then the PDF attached."""
    data = file.file.read(60 * 1024 * 1024 + 1)
    if len(data) > 60 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="That PDF is over 60 MB")
    if not data.lstrip()[:5].startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="That isn't a PDF file")
    from app.datasheet_read import read, read_general
    try:
        # kind=general: automation and other non-light products - no lighting specs
        return read_general(data, file.filename or "") if kind == "general" else read(data, file.filename or "")
    except Exception:
        raise HTTPException(status_code=400, detail="Couldn't read that PDF - fill the form by hand")


# ---------- Products from a supplier bill (PDF) ----------
def _bill_code(spec):
    m = re.search(r"^\s*code\s*:\s*(.+)$", spec or "", re.I | re.M)
    return " ".join(m.group(1).split()).upper() if m else ""


def _bill_short(desc):
    """Automation names stay short: a long bill text up to its first comma."""
    d = " ".join((desc or "").split())
    if len(d) > 40:
        first = re.split(r",|\s[-–]\s|\(", d)[0].strip()
        if len(first.split()) >= 3:
            d = first
    return d


def _bill_match(db, code, name, brand, category):
    """A product already in the list: the same supplier code, or the same name and brand."""
    code = (code or "").strip().upper()
    std = naming.standard_name(name, brand, category).upper() if name else ""
    b = (brand or "").strip().upper()
    best = None
    for p in db.query(models.Product).all():
        if code and (_bill_code(p.spec_summary) == code or (p.sku or "").upper() == code):
            hit = True
        else:
            hit = bool(std) and p.name.upper() == std and (p.brand or "").strip().upper() == b
        if hit and (best is None or (p.is_active and not best.is_active)):
            best = p
    return best


def _bill_auto_cat(text):
    """Automation category from the words of a bill line (tried before the general guess)."""
    from app.categories import CCTV_RE, WIFI_RE, MUSIC_RE
    t = text.lower()
    for pat, cat in [(r"cable|pipe|piping|conduit|accessor|enclosure", "Automation Accessories"),
                     (CCTV_RE, "CCTV"),
                     (WIFI_RE + r"|\bpoe\b", "Wi-Fi & Network"),
                     (MUSIC_RE, "Background Music"),
                     (r"\bframe\b|cover|plate|\bpb\b|\d+pb\b|push|keypad|touch", "Keypads & Switches"),
                     (r"controller|server|gateway|processor|domovea|interface|module|power supply|actuator", "Lighting Control")]:
        if re.search(pat, t):
            return cat
    return ""


def _bill_cats(kind):
    from app.categories import PRODUCT_CATEGORIES, AUTOMATION_CATEGORIES
    return AUTOMATION_CATEGORIES if kind == "automation" else [c for c in PRODUCT_CATEGORIES if c not in AUTOMATION_CATEGORIES]


@router.post("/from-bill/read")
def bill_read(file: UploadFile = File(...), kind: str = "light", db: Session = Depends(get_db)):
    """Read a supplier bill / invoice PDF: its item lines, each with a suggested
    name and category, and the product it already is (if any). Nothing saved."""
    from app import bill_read as br
    from app.categories import classify
    data = file.file.read(30 * 1024 * 1024 + 1)
    if len(data) > 30 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="That PDF is over 30 MB")
    if not data.lstrip()[:5].startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="That isn't a PDF file")
    try:
        res = br.read(data, file.filename or "")
    except Exception:
        raise HTTPException(status_code=400, detail="Couldn't read that PDF")
    if not res["lines"]:
        raise HTTPException(status_code=400, detail="No item lines found (qty x price = amount). Is it a scanned bill?")
    kind = "automation" if kind == "automation" else "light"
    cats = _bill_cats(kind)
    for ln in res["lines"]:
        if kind == "automation":
            cat = ("Testing & Commissioning" if ln["service"] else
                   _bill_auto_cat(ln["description"]) or classify(ln["description"] + " " + ln["section"]))
        else:
            cat = classify(ln["description"] + " " + ln["section"])
        ln["category"] = cat if cat in cats else ""
        ln["name"] = naming.standard_name(_bill_short(ln["description"]) if kind == "automation" else ln["description"],
                                          ln["brand"], ln["category"])
        p = _bill_match(db, ln["code"], ln["name"], ln["brand"], ln["category"])
        ln["match"] = ({"id": p.id, "sku": p.sku, "name": p.name, "category": p.category,
                        "cost_amount": p.cost_amount, "cost_currency": p.cost_currency} if p else None)
        if p and p.category in cats:
            ln["category"] = p.category
        ln["use"] = not ln["service"]
    res["kind"] = kind
    res["categories"] = cats
    return res


class BillLine(BaseModel):
    use: bool = True
    match_id: Optional[int] = None
    code: str = ""
    name: str = ""
    description: str = ""
    brand: str = ""
    category: str = ""
    unit: str = "pcs"
    unit_price: float = 0.0


class BillApply(BaseModel):
    kind: str = "light"
    currency: str = "AED"
    supplier: str = ""
    lines: List[BillLine]


@router.post("/from-bill/apply")
def bill_apply(payload: BillApply, db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    """Ticked bill lines: new ones become products, ones already in the list get the bill's cost."""
    kind = "automation" if payload.kind == "automation" else "light"
    cats = _bill_cats(kind)
    cur = (payload.currency or "AED").upper()
    if cur not in fx.CURRENCIES:
        raise HTTPException(status_code=400, detail="Currency must be AED, USD or EUR")
    supplier = " ".join((payload.supplier or "").split()) or None
    rates = fx.rates(db)
    created, updated = [], []
    for i, ln in enumerate(payload.lines, 1):
        if not ln.use:
            continue
        if ln.unit_price < 0:
            raise HTTPException(status_code=400, detail=f"Line {i}: price can't be negative")
        p = db.query(models.Product).get(ln.match_id) if ln.match_id else None
        if p:
            p.cost_amount, p.cost_currency = round(ln.unit_price, 4), cur
            if supplier and not p.supplier:
                p.supplier = supplier
            if not p.is_active:
                p.is_active = True
            fx.apply_cost(p, rates)
            log_activity(db, current.username, "product", p.id, f"{p.sku} — {p.name}", "updated",
                         f"cost {ln.unit_price:g} {cur} from supplier bill")
            updated.append(p.sku)
            continue
        name = " ".join((ln.name or ln.description).split())
        if not name:
            raise HTTPException(status_code=400, detail=f"Line {i}: name is empty")
        if ln.category not in cats:
            raise HTTPException(status_code=400, detail=f"Line {i} ({name[:40]}): choose a category")
        code = " ".join((ln.code or "").split()).upper()
        desc = " ".join((ln.description or "").split())
        spec = "\n".join(x for x in [f"Code: {code}" if code else "",
                                       desc if desc.upper() != name.upper() else ""] if x) or None
        data = _standardise(db, {"sku": "", "name": name, "brand": (ln.brand or "").strip().upper() or None,
                                 "category": ln.category, "supplier": supplier, "unit": (ln.unit or "pcs")[:32],
                                 "spec_summary": spec})
        p = models.Product(**data, cost_amount=round(ln.unit_price, 4), cost_currency=cur, landed_pct=20.0,
                           selling_price=0.0, reorder_level=0, is_active=True,
                           datasheet_mode="none" if ln.category == "Testing & Commissioning" else "supplier",
                           no_datasheet=ln.category == "Testing & Commissioning")
        fx.apply_cost(p, rates)
        db.add(p)
        db.flush()
        log_activity(db, current.username, "product", p.id, f"{p.sku} — {p.name}", "created", "from supplier bill")
        created.append(p.sku)
    db.commit()
    return {"created": created, "updated": updated}


@router.post("/bulk-delete/check")
def bulk_delete_check(payload: schemas.IdsIn, db: Session = Depends(get_db),
                      current: models.User = Depends(auth.require_admin)):
    """What deleting these products would touch, shown before confirming."""
    ids = [p.id for p in db.query(models.Product).filter(models.Product.id.in_(payload.ids)).all()]
    return product_removal.impact(db, ids)


@router.post("/bulk-delete")
def bulk_delete(payload: schemas.IdsIn, db: Session = Depends(get_db),
                current: models.User = Depends(auth.require_admin)):
    """Deletes the ticked products for good (admin only). Quotation and order
    lines keep their text; stock records and datasheets go with them."""
    products = db.query(models.Product).filter(models.Product.id.in_(payload.ids)).all()
    if not products:
        raise HTTPException(status_code=400, detail="Nothing selected.")
    n = product_removal.remove_products(db, products, current.username, "deleted with others (bulk)")
    db.commit()
    return {"deleted": n}


@router.delete("/{product_id}", status_code=204)
def deactivate_product(product_id: int, db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    product = db.query(models.Product).get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    product.is_active = False
    log_activity(db, current.username, "product", product.id, f"{product.sku} — {product.name}", "deleted")
    db.commit()
    return None


@router.post("/{product_id}/image", response_model=schemas.ProductOut)
def upload_product_image(product_id: int, file: UploadFile = File(...), db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    product = db.query(models.Product).get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    product.image_path = save_product_image(file)
    log_activity(db, current.username, "product", product.id, f"{product.sku} — {product.name}", "updated", "Photo changed")
    db.commit()
    db.refresh(product)
    return product


@router.post("/{product_id}/image-from-datasheet", response_model=schemas.ProductOut)
def image_from_datasheet(product_id: int, db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    """Take the product photo (not the dimension drawing) from its newest uploaded datasheet PDF."""
    import io
    import os
    from starlette.datastructures import Headers, UploadFile as StarUpload
    from app.datasheet_read import photo_from_pdf
    from app.utils import url_to_disk_path
    product = db.query(models.Product).get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    sheet = (db.query(models.Datasheet).filter(models.Datasheet.product_id == product_id)
             .order_by(models.Datasheet.uploaded_at.desc()).first())
    path = url_to_disk_path(sheet.file_path) if sheet else None
    if not path or not os.path.exists(path):
        raise HTTPException(status_code=400, detail="Upload the datasheet PDF first")
    try:
        raw = photo_from_pdf(open(path, "rb").read())
    except Exception:
        raw = None
    if not raw:
        raise HTTPException(status_code=400, detail="No photo found in the datasheet")
    up = StarUpload(file=io.BytesIO(raw), filename="photo.jpg", headers=Headers({"content-type": "image/jpeg"}))
    product.image_path = save_product_image(up)
    log_activity(db, current.username, "product", product.id, f"{product.sku} — {product.name}", "updated",
                 "Photo taken from the datasheet")
    db.commit()
    db.refresh(product)
    return product


class AccessoryIn(BaseModel):
    code: str
    name: str
    colours: List[str] = []
    photo: Optional[str] = None  # JPEG data URL, as read from the datasheet


class AccessoriesIn(BaseModel):
    brand: Optional[str] = None
    supplier: Optional[str] = None
    used_for: Optional[str] = None  # e.g. "230V ON/OFF surface / suspended track"
    category: Optional[str] = None  # "Track Accessories" or "Accessories"
    items: List[AccessoryIn]


@router.post("/accessories")
def add_accessories(payload: AccessoriesIn, db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    """The accessories ticked from a datasheet's list, each made a product:
    category Accessories, no datasheet of its own, the colour picked on the
    quote line. One already in the app (same name and brand) is left as it is."""
    import base64
    import io
    from starlette.datastructures import Headers, UploadFile as StarUpload
    from app.datasheet_read import COLOUR_NAMES
    created, skipped = [], []
    brand = (payload.brand or "").strip().upper() or None
    category = payload.category if payload.category in ("Accessories", "Track Accessories") else "Accessories"
    for it in payload.items[:80]:
        name = naming.standard_name(it.name, brand, category)
        if not name:
            continue
        if db.query(models.Product).filter(models.Product.name == name,
                                           models.Product.brand == brand).first():
            skipped.append(name)
            continue
        code = " ".join(it.code.split())[:40]
        cols = [c for c in it.colours if re.fullmatch(r"\d{2}", c)][:8]
        spec = [f"Code: {code}"]
        if payload.used_for:
            spec.append("For: " + " ".join(payload.used_for.split())[:120])
        options = None
        if cols:
            names = [COLOUR_NAMES.get(c, "Colour " + c) for c in cols]
            spec.append("Finish: " + " / ".join(names))
            options = {"code": code + " {colour}",
                       "groups": [{"key": "colour", "label": "Colour",
                                   "choices": [{"label": n, "code": c} for n, c in zip(names, cols)]}]}
        data = _standardise(db, {"sku": "", "name": it.name, "brand": brand, "category": category,
                                 "options": options})
        product = models.Product(**data, supplier=(payload.supplier or brand), unit="pcs",
                                 spec_summary="\n".join(spec), datasheet_mode="none", no_datasheet=True,
                                 cost_currency="AED", cost_amount=0.0, cost_price=0.0, selling_price=0.0)
        db.add(product)
        db.flush()
        if it.photo and it.photo.startswith("data:image/jpeg;base64,"):
            try:
                raw = base64.b64decode(it.photo.split(",", 1)[1])
                up = StarUpload(file=io.BytesIO(raw), filename="photo.jpg", headers=Headers({"content-type": "image/jpeg"}))
                product.image_path = save_product_image(up)
            except Exception:
                pass  # photo is optional
        log_activity(db, current.username, "product", product.id, f"{product.sku} — {product.name}", "created",
                     "accessory from datasheet")
        created.append(product.name)
    db.commit()
    return {"created": created, "skipped": skipped}


@router.put("/{product_id}/category")
def set_category(product_id: int, category: str = "", db: Session = Depends(get_db),
                 current: models.User = Depends(auth.get_current_user)):
    """Just the category (e.g. checking the products a quotation import added)."""
    from app.categories import PRODUCT_CATEGORIES
    product = db.query(models.Product).get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    if category and category not in PRODUCT_CATEGORIES:
        raise HTTPException(status_code=400, detail="Unknown category")
    product.category = category or None
    log_activity(db, current.username, "product", product.id, f"{product.sku} — {product.name}", "updated",
                 "category: " + (category or "none"))
    db.commit()
    return {"category": product.category}


@router.get("/{product_id}/usage")
def product_usage(product_id: int, db: Session = Depends(get_db)):
    """Stock by warehouse, what open jobs still need, and where it's been quoted."""
    from app import workflow
    product = db.query(models.Product).get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    stock = []
    for wh in db.query(models.Warehouse).order_by(models.Warehouse.name).all():
        qty = workflow.on_hand(db, product_id, wh.id)
        if qty or any(m.warehouse_id == wh.id for m in product.stock_movements):
            stock.append({"warehouse": wh.name, "on_hand": qty})
    total = sum(s["on_hand"] for s in stock)

    reserved = []
    for p in db.query(models.Project).filter(models.Project.status != models.ProjectStatus.closed).all():
        gq = workflow.governing_quotation(p)
        if not gq or gq.status != models.DocStatus.accepted:
            continue
        if not any(i.product_id == product_id for i in gq.items):
            continue
        row = next((r for r in workflow.project_materials(db, p)["rows"] if r["product_id"] == product_id), None)
        if row and row["balance"]:
            reserved.append({"project_id": p.id, "project_number": p.project_number, "name": p.name, "qty": row["balance"]})
    reserved_total = sum(r["qty"] for r in reserved)

    quotes = []
    rows = (db.query(models.QuotationItem).filter(models.QuotationItem.product_id == product_id)
            .join(models.Quotation).order_by(models.Quotation.created_at.desc()).limit(15).all())
    for it in rows:
        q = it.quotation
        quotes.append({"id": q.id, "quote_number": q.quote_number, "status": q.status.value,
                       "customer": q.customer.name if q.customer else "", "quantity": it.quantity,
                       "unit_price": it.unit_price, "created_at": q.created_at.isoformat()})

    return {"stock": stock, "on_hand": total, "reserved": reserved, "reserved_total": reserved_total,
            "available": total - reserved_total, "reorder_level": product.reorder_level or 0,
            "quotations": quotes}
