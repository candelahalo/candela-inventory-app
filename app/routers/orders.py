"""
Supplier orders (purchase orders): everything from placing an order with a
supplier to handing the goods over to the client.

    ordered -> ready at supplier -> shipped -> arrived -> customs cleared
            -> received into stock -> delivered to client

The stage follows the dates filled in, so nobody has to remember to move it.
Receiving books product lines into stock; delivering issues them from stock
to the project (which moves the project to Delivered once everything on its
quotation has gone to site).
"""
import os
import re
from collections import OrderedDict
from datetime import datetime
from typing import Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import auth, models, schemas, workflow
from app.database import get_db
from app.utils import log_activity

router = APIRouter(prefix="/orders", tags=["Supplier orders"],
                   dependencies=[Depends(auth.get_current_user)])

HEADER_FIELDS = [
    "supplier_ref", "project_id", "order_date", "expected_date", "notes",
    "payment_terms", "advance_paid_date", "balance_paid_date", "ready_expected", "ready_date",
    "ship_mode", "incoterm", "forwarder", "tracking_no", "dispatch_date", "arrived_date",
    "customs_agent", "customs_ref", "cleared_date", "delivery_planned", "delivered_date",
    "delivery_note", "delivered_to", "exchange_rate",
]


def _label(po):
    return f"{po.po_number} — {po.supplier}"


def _next_po_number(db: Session) -> str:
    """Next PO number after the highest ever issued (never reused)."""
    highest = 0
    for (num,) in db.query(models.PurchaseOrder.po_number).all():
        m = re.match(r"PO-(\d+)", num or "")
        if m:
            highest = max(highest, int(m.group(1)))
    return f"PO-{highest + 1:05d}"


def _get(db, order_id) -> models.PurchaseOrder:
    po = db.query(models.PurchaseOrder).get(order_id)
    if not po:
        raise HTTPException(status_code=404, detail="Order not found")
    return po


def _restage(po):
    """Keep the stored stage in step with the dates and quantities."""
    po.status = po.derive_status()
    if po.status in ("received", "delivered") and not po.received_date and po.qty_received >= po.qty_ordered:
        po.received_date = datetime.utcnow()


def _check_refs(db, payload):
    if not payload.supplier.strip():
        raise HTTPException(status_code=400, detail="Enter the supplier.")
    if not payload.items:
        raise HTTPException(status_code=400, detail="Add at least one line.")
    if payload.exchange_rate is not None and not 0 < payload.exchange_rate <= 100:
        raise HTTPException(status_code=400, detail="The exchange rate should be AED for 1 unit, e.g. 3.6725")
    if payload.project_id and not db.query(models.Project).get(payload.project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    for it in payload.items:
        if it.quantity <= 0:
            raise HTTPException(status_code=400, detail="Every line needs a quantity above zero.")
        if it.stock_qty < 0 or it.stock_qty > it.quantity:
            raise HTTPException(status_code=400, detail="The stock part of a line must be between 0 and its quantity.")
        if it.product_id and not db.query(models.Product).get(it.product_id):
            raise HTTPException(status_code=400, detail="A line's product no longer exists.")
        if not it.product_id and not (it.description or "").strip():
            raise HTTPException(status_code=400, detail="A line without a product needs a description.")


def _apply_header(po, payload):
    po.supplier = payload.supplier.strip()
    for f in HEADER_FIELDS:
        v = getattr(payload, f)
        if isinstance(v, str):
            v = v.strip() or None
        setattr(po, f, v)
    po.currency = (payload.currency or "AED").strip()[:8] or "AED"
    if payload.cancelled:
        po.status = "cancelled"
    elif po.status == "cancelled":
        po.status = "draft"  # re-opened; _restage works out the real stage


@router.get("/", response_model=List[schemas.PurchaseOrderOut])
def list_orders(project_id: Optional[int] = None, quotation_id: Optional[int] = None, db: Session = Depends(get_db)):
    q = db.query(models.PurchaseOrder)
    if project_id:
        q = q.filter(models.PurchaseOrder.project_id == project_id)
    if quotation_id:
        q = q.filter(models.PurchaseOrder.quotation_id == quotation_id)
    return q.order_by(models.PurchaseOrder.created_at.desc(), models.PurchaseOrder.id.desc()).all()


@router.get("/suppliers")
def suppliers(db: Session = Depends(get_db)):
    """Supplier names used before (and product brands), for the type-ahead."""
    names = sorted({r[0] for r in db.query(models.PurchaseOrder.supplier).distinct().all() if r[0]}, key=str.lower)
    seen = {n.lower() for n in names}
    brands = sorted({b for (b,) in db.query(models.Product.brand).distinct().all() if b and b.lower() not in seen})
    return names + brands


@router.get("/from-project/{project_id}")
def lines_from_project(project_id: int, db: Session = Depends(get_db)):
    """Lines to order for a project: what its quotation needs and stock
    can't cover, plus its custom lines (things never kept in stock)."""
    project = db.query(models.Project).get(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    quote = workflow.governing_quotation(project)
    if not quote:
        return {"quotation": None, "lines": []}
    mats = workflow.project_materials(db, project)
    costs = {}
    for it in quote.items:
        if it.product_id and it.unit_cost:
            costs.setdefault(it.product_id, it.unit_cost)
    lines = []
    for r in mats["rows"]:
        if r["shortfall"] > 0:
            prod = db.query(models.Product).get(r["product_id"])
            lines.append({"product_id": r["product_id"], "description": f"{r['sku']} — {r['name']}",
                          "quantity": r["shortfall"],
                          "unit_cost": costs.get(r["product_id"], prod.cost_price if prod else 0.0)})
    for it in quote.items:
        if not getattr(it, "product_id", None):
            lines.append({"product_id": None, "description": _line_text(it), "quantity": it.quantity,
                          "unit_cost": it.unit_cost or 0.0})
    return {"quotation": quote.quote_number, "lines": lines}


# ---------- splitting a client quotation into supplier orders ----------

def _line_text(it):
    """Short order-line text from a quotation line: type code, product, key spec."""
    desc = [l.strip() for l in (it.description or "").split("\n") if l.strip()]
    keep = [l for l in desc if not l.lower().startswith(("brand:", "location:", "warranty:"))]
    head = f"{it.product.sku} — {it.product.name}" if getattr(it, "product", None) else ""
    parts = [p for p in [it.type_code, head] + keep[:4] if p]
    if getattr(it, "runs", None):
        parts.append("Runs: " + it.runs_text)
    return " · ".join(parts)[:500]


# Candela's own brands: made by different suppliers (local or China), so the
# brand says nothing about who to order from.
OWN_BRANDS = ("HALO", "RUHA")
OWN_BRAND_SUPPLIER = "HALO - supplier to confirm (local / China)"


def _supplier_of(it):
    if (getattr(it, "supplier", None) or "").strip():  # from the costing sheet
        return it.supplier.strip()
    prod = getattr(it, "product", None)
    if prod is not None and prod.supplier:
        return prod.supplier.strip()
    brand = prod.brand if prod is not None and prod.brand else None
    if not brand:
        for l in (it.description or "").split("\n"):
            m = re.match(r"\s*Brand\s*:\s*(.+)", l, re.I)
            if m:
                brand = m.group(1).strip()
                break
    if not brand:
        return "Supplier to confirm"
    if re.sub(r"[^A-Z]", " ", brand.upper()).split()[0] in OWN_BRANDS:
        return OWN_BRAND_SUPPLIER
    return brand.strip()


def _order_price(it):
    """Currency and unit cost for an order line: a product costed in USD or EUR
    is ordered at its supplier price in that currency, and one with a landed %
    at its plain AED supplier price (freight and duty aren't paid to the
    supplier); anything else at the AED cost the quotation was made with."""
    if getattr(it, "supplier_price", None) and (getattr(it, "supplier_currency", None) or "") in ("USD", "EUR", "AED"):
        return it.supplier_currency, it.supplier_price  # the costing sheet's supplier price
    prod = getattr(it, "product", None)
    if prod is not None and prod.cost_amount is not None:
        if prod.cost_currency in ("USD", "EUR"):
            return prod.cost_currency, prod.cost_amount
        if prod.landed_pct:
            return "AED", prod.cost_amount
    return "AED", it.unit_cost or 0.0


class FromQuotePlan(BaseModel):
    # "<supplier>|<currency>" of a group -> the supplier to order it from; groups
    # given the same supplier (in the same currency) become one order
    suppliers: Dict[str, str] = {}
    remember: bool = False  # save the chosen supplier as the products' usual supplier


def _part_price(part):
    """What the factory is paid for a part: its supplier price (USD / EUR, or AED without the landed %)."""
    if part.cost_amount is not None and part.cost_currency in ("USD", "EUR", "AED"):
        return part.cost_currency, part.cost_amount
    return "AED", part.cost_price or 0.0


def _kit_parts(db, product_id):
    if not product_id:
        return []
    return db.query(models.ProductPart).filter(models.ProductPart.kit_id == product_id).order_by(models.ProductPart.id).all()


def _as_parts(db, it, qty):
    """A quote line for a kit, as the parts the factory sends: [(line, currency, cost, qty, supplier)]."""
    from types import SimpleNamespace
    out = []
    for pp in _kit_parts(db, it.product_id):
        part = pp.part
        line = SimpleNamespace(product_id=part.id, product=part, kit_id=it.product_id, kit_name=it.product.name, type_code=it.type_code, runs=None,
                               description="\n".join(filter(None, [f"For: {it.product.name}",
                                                                    f"Factory model: {part.factory_ref}" if part.factory_ref else ""])),
                               unit=part.unit, supplier=None)
        currency, cost = _part_price(part)
        n = qty * pp.qty
        out.append((line, currency, cost, int(n) if float(n).is_integer() else n, (part.supplier or "").strip() or _supplier_of(it)))
    return out


def _quote_groups(db, quote, missing):
    """What would be ordered from a quotation, grouped by supplier and currency.
    A kit (KRILL M FIXED) is ordered as its parts (TL frame + CPM 60 fixed module)."""
    left = {k["key"]: k["missing"] for k in coverage(db, quote)} if missing else None
    groups = OrderedDict()
    for it in quote.items:
        qty = it.quantity
        if left is not None:
            k = _cov_key(it)
            qty = min(qty, left.get(k, 0))
            if qty <= 0:
                continue
            left[k] -= qty
        parts = _as_parts(db, it, qty)
        if parts:
            for line, currency, cost, pqty, supplier in parts:
                groups.setdefault((supplier, currency), []).append((line, cost, pqty))
            continue
        currency, cost = _order_price(it)
        groups.setdefault((_supplier_of(it), currency), []).append((it, cost, qty))
    return groups


def _get_quote(db, quotation_id):
    quote = db.query(models.Quotation).get(quotation_id)
    if not quote:
        raise HTTPException(status_code=404, detail="Quotation not found")
    return quote


@router.post("/from-quotation/{quotation_id}/plan")
def plan_from_quotation(quotation_id: int, missing: bool = False, db: Session = Depends(get_db),
                        current: models.User = Depends(auth.get_current_user)):
    """The supplier groups a quotation would be ordered in, before anything is made."""
    quote = _get_quote(db, quotation_id)
    out = []
    for (supplier, currency), lines in _quote_groups(db, quote, missing).items():
        out.append({"key": f"{supplier}|{currency}", "supplier": supplier, "currency": currency,
                    "set": any(getattr(it, "product", None) is not None and (it.product.supplier or "").strip()
                               for it, _, _ in lines),
                    "lines": [{"text": (f"{it.product.name} (for {it.kit_name})" if getattr(it, "kit_id", None)
                                        else _line_text(it).split("\n")[0][:90]), "qty": qty} for it, _, qty in lines],
                    "value": round(sum(c * q for _, c, q in lines), 2)})
    return out


@router.post("/from-quotation/{quotation_id}", response_model=List[schemas.PurchaseOrderOut], status_code=201)
def orders_from_quotation(quotation_id: int, missing: bool = False, payload: Optional[FromQuotePlan] = Body(None),
                          db: Session = Depends(get_db), current: models.User = Depends(auth.get_current_user)):
    """One draft order per supplier (and currency) with every line of the
    quotation, so the whole job can be ordered in one go. Quantities include
    spares as quoted. Products costed in USD or EUR are ordered at that price;
    the rest at the quotation's AED cost. The supplier of each group can be
    changed first; groups given the same supplier become one order."""
    quote = _get_quote(db, quotation_id)
    payload = payload or FromQuotePlan()
    raw = _quote_groups(db, quote, missing)
    if not raw:
        raise HTTPException(status_code=400, detail="Everything on this quotation is ordered already")
    groups = OrderedDict()
    for (supplier, currency), lines in raw.items():
        chosen = (payload.suppliers.get(f"{supplier}|{currency}") or supplier).strip()[:255] or supplier
        groups.setdefault((chosen, currency), []).extend(lines)
        if payload.remember and chosen != "Supplier to confirm":
            for it, _, _ in lines:
                prod = getattr(it, "product", None)
                if prod is not None and (prod.supplier or "").strip() != chosen:
                    prod.supplier = chosen
    created = []
    for (supplier, currency), lines in groups.items():
        po = models.PurchaseOrder(po_number=_next_po_number(db), supplier=supplier, status="draft",
                                  project_id=quote.project_id, quotation_id=quote.id, currency=currency,
                                  notes=f"From quotation {quote.quote_number}")
        for it, cost, qty in lines:
            po.items.append(models.PurchaseOrderItem(
                product_id=getattr(it, "product_id", None), kit_id=getattr(it, "kit_id", None), description=_line_text(it),
                quantity=int(round(qty)), unit_cost=cost, received_qty=0, delivered_qty=0))
        db.add(po)
        db.flush()
        log_activity(db, current.username, "order", po.id, _label(po), "created",
                     f"from {quote.quote_number}{' (not ordered items)' if missing else ''} · {len(lines)} line{'s' if len(lines) != 1 else ''}")
        created.append(po)
    db.commit()
    for po in created:
        db.refresh(po)
    return created


class CombineIn(BaseModel):
    ids: List[int]
    supplier: str


@router.post("/combine", response_model=schemas.PurchaseOrderOut)
def combine_orders(payload: CombineIn, db: Session = Depends(get_db),
                   current: models.User = Depends(auth.get_current_user)):
    """Put draft orders together into one (the oldest), under one supplier.
    Only drafts, in one currency, for the same project."""
    ids = list(dict.fromkeys(payload.ids))
    supplier = (payload.supplier or "").strip()[:255]
    if len(ids) < 2:
        raise HTTPException(status_code=400, detail="Tick at least two orders to combine.")
    if not supplier:
        raise HTTPException(status_code=400, detail="Give the supplier for the combined order.")
    pos = db.query(models.PurchaseOrder).filter(models.PurchaseOrder.id.in_(ids)).order_by(models.PurchaseOrder.id).all()
    if len(pos) != len(ids):
        raise HTTPException(status_code=404, detail="One of the orders no longer exists.")
    if any(p.status != "draft" for p in pos):
        raise HTTPException(status_code=400, detail="Only draft orders (not placed yet) can be combined: "
                            + ", ".join(p.po_number for p in pos if p.status != "draft"))
    if len({p.currency or "AED" for p in pos}) > 1:
        raise HTTPException(status_code=400, detail="These orders are in different currencies ("
                            + ", ".join(sorted({p.currency or 'AED' for p in pos})) + "). Combine the ones in the same currency.")
    if len({p.project_id for p in pos}) > 1:
        raise HTTPException(status_code=400, detail="These orders are for different projects. Combine orders of one project.")
    keep, rest = pos[0], pos[1:]
    for p in rest:
        for li in list(p.items):
            same = next((k for k in keep.items if k.product_id and k.product_id == li.product_id
                         and abs((k.unit_cost or 0) - (li.unit_cost or 0)) < 1e-6), None)
            if same:
                same.quantity += li.quantity
                same.stock_qty = (same.stock_qty or 0) + (li.stock_qty or 0)
            else:
                keep.items.append(models.PurchaseOrderItem(
                    product_id=li.product_id, kit_id=li.kit_id, description=li.description, quantity=li.quantity,
                    unit_cost=li.unit_cost, received_qty=0, delivered_qty=0, stock_qty=li.stock_qty or 0))
    if len({p.quotation_id for p in pos}) > 1:
        keep.quotation_id = None
    notes = [n for n in dict.fromkeys((p.notes or "").strip() for p in pos) if n]
    keep.notes = "\n".join(notes) or None
    keep.supplier = supplier
    merged = ", ".join(p.po_number for p in rest)
    for p in rest:
        log_activity(db, current.username, "order", p.id, _label(p), "deleted", f"combined into {keep.po_number}")
        doc = p.supplier_doc_path
        db.delete(p)
        if doc:
            try:
                os.remove(doc)
            except OSError:
                pass
    log_activity(db, current.username, "order", keep.id, _label(keep), "updated", f"combined with {merged} · supplier {supplier}")
    db.commit()
    db.refresh(keep)
    return keep


# ---------- what an accepted quotation still needs ordering ----------
SERVICE_RE = re.compile(r"install|commission|testing|programming|labou?r|supervis|drawing|\bfees?\b|transport|delivery charge|"
                        r"freight|mobili[sz]ation|engineering|cad\b|site visit", re.I)


def _cov_key(it):
    return ("p", it.product_id) if it.product_id else ("t", _line_text(it).lower())


def _is_service(it):
    prod = getattr(it, "product", None)
    if prod is not None:
        return (prod.category or "") == "Testing & Commissioning"
    return bool(SERVICE_RE.search(it.description or "")) or (it.unit or "").lower() in ("lot", "ls", "l.s", "job")


def coverage(db, quote):
    """Each thing a quotation needs, with how much is on supplier orders (not cancelled,
    raised from this quotation or for its project) and how much went from stock to the
    project; "missing" is what nobody has ordered yet. Service lines are left out."""
    need = OrderedDict()
    for it in quote.items:
        if not it.quantity or _is_service(it):
            continue
        k = _cov_key(it)
        row = need.setdefault(k, {"key": k, "product_id": it.product_id, "text": _line_text(it),
                                  "type_code": it.type_code or "", "needed": 0, "ordered": 0, "issued": 0})
        row["needed"] += it.quantity
    if not need:
        return []
    orders = db.query(models.PurchaseOrder).filter(models.PurchaseOrder.status != "cancelled")
    if quote.project_id:
        orders = orders.filter((models.PurchaseOrder.quotation_id == quote.id)
                               | (models.PurchaseOrder.project_id == quote.project_id))
    else:
        orders = orders.filter(models.PurchaseOrder.quotation_id == quote.id)
    # a kit is covered by its parts: as many kits as the scarcest part makes
    kits = {k[1]: {pp.part_id: pp.qty for pp in _kit_parts(db, k[1])} for k in need if k[0] == "p"}
    kits = {kid: parts for kid, parts in kits.items() if parts}
    part_ordered, part_issued = {}, {}
    for po in orders.all():
        for li in po.items:
            if li.kit_id in kits and li.product_id in kits[li.kit_id]:
                part_ordered[(li.kit_id, li.product_id)] = part_ordered.get((li.kit_id, li.product_id), 0) + li.site_qty
                continue
            k = ("p", li.product_id) if li.product_id else ("t", (li.description or "").lower())
            if k in need:
                need[k]["ordered"] += li.site_qty
    if quote.project_id:
        part_of = {}
        for kid, parts in kits.items():
            for pid in parts:
                part_of.setdefault(pid, []).append(kid)
        for m in db.query(models.StockMovement).filter(models.StockMovement.project_id == quote.project_id).all():
            sign = 1 if m.movement_type == models.MovementType.out else -1 if m.movement_type == models.MovementType.in_ else 0
            k = ("p", m.product_id)
            if k in need and m.product_id not in kits:
                need[k]["issued"] += sign * m.quantity
            for kid in part_of.get(m.product_id, []):
                part_issued[(kid, m.product_id)] = part_issued.get((kid, m.product_id), 0) + sign * m.quantity
    for kid, parts in kits.items():
        need[("p", kid)]["ordered"] += min(int(part_ordered.get((kid, pid), 0) // q) for pid, q in parts.items())
        need[("p", kid)]["issued"] += min(int(max(0, part_issued.get((kid, pid), 0)) // q) for pid, q in parts.items())
    for r in need.values():
        r["issued"] = max(0, r["issued"])
        r["missing"] = max(0, r["needed"] - r["ordered"] - r["issued"])
    return list(need.values())


@router.get("/not-ordered")
def not_ordered(db: Session = Depends(get_db)):
    """Accepted quotations (of jobs still running) with lines nobody has ordered yet."""
    out = []
    done = {models.ProjectStatus.closed} | ({models.ProjectStatus.cancelled} if hasattr(models.ProjectStatus, "cancelled") else set())
    quotes = db.query(models.Quotation).filter(models.Quotation.status == models.DocStatus.accepted).all()
    for q in sorted(quotes, key=lambda x: (x.created_at, x.id), reverse=True):
        p = q.project
        if p is not None and p.status in done:
            continue
        rows = [r for r in coverage(db, q) if r["missing"] > 0]
        if not rows:
            continue
        out.append({"quotation_id": q.id, "quote_number": q.quote_number,
                    "customer": (q.customer.company or q.customer.name) if q.customer else "",
                    "project_id": q.project_id, "project_number": p.project_number if p else None,
                    "project_name": p.name if p else None,
                    "lines": [{"text": r["text"], "type_code": r["type_code"], "needed": r["needed"],
                               "ordered": r["ordered"], "issued": r["issued"], "missing": r["missing"]} for r in rows],
                    "missing_qty": sum(r["missing"] for r in rows)})
    return out


# ---------- create / edit ----------

@router.post("/", response_model=schemas.PurchaseOrderOut, status_code=201)
def create_order(payload: schemas.PurchaseOrderIn, db: Session = Depends(get_db),
                 current: models.User = Depends(auth.get_current_user)):
    _check_refs(db, payload)
    po = models.PurchaseOrder(po_number=_next_po_number(db), status="draft")
    _apply_header(po, payload)
    for it in payload.items:
        po.items.append(models.PurchaseOrderItem(
            product_id=it.product_id, description=it.description, quantity=it.quantity,
            unit_cost=it.unit_cost or 0.0, received_qty=0, delivered_qty=0,
            stock_qty=it.stock_qty if it.product_id else 0))
    db.add(po)
    db.flush()
    _restage(po)
    log_activity(db, current.username, "order", po.id, _label(po), "created",
                 f"{len(po.items)} line{'s' if len(po.items) != 1 else ''}")
    db.commit()
    db.refresh(po)
    return po


@router.get("/{order_id}", response_model=schemas.PurchaseOrderOut)
def get_order(order_id: int, db: Session = Depends(get_db)):
    return _get(db, order_id)


@router.put("/{order_id}", response_model=schemas.PurchaseOrderOut)
def update_order(order_id: int, payload: schemas.PurchaseOrderIn, db: Session = Depends(get_db),
                 current: models.User = Depends(auth.get_current_user)):
    po = _get(db, order_id)
    _check_refs(db, payload)
    if payload.cancelled and po.qty_received:
        raise HTTPException(status_code=400, detail="Goods have already been received on this order, so it can't be cancelled.")
    existing = {i.id: i for i in po.items}
    keep_ids = {it.id for it in payload.items if it.id in existing}
    for i in po.items:
        if i.id not in keep_ids and ((i.received_qty or 0) > 0 or (i.delivered_qty or 0) > 0):
            raise HTTPException(status_code=400, detail="A line that has had goods received can't be removed.")
    for it in payload.items:
        if it.id in existing:
            floor = max(existing[it.id].received_qty or 0, existing[it.id].delivered_qty or 0)
            if it.quantity < floor:
                raise HTTPException(status_code=400, detail=f"A line can't be set below the {floor} already received.")
            if it.quantity - it.stock_qty < (existing[it.id].delivered_qty or 0):
                raise HTTPException(status_code=400, detail="A line's stock part can't take what's already been delivered to the project.")

    old_stage = po.status
    _apply_header(po, payload)
    for i in list(po.items):
        if i.id not in keep_ids:
            po.items.remove(i)
    for it in payload.items:
        if it.id in existing:
            line = existing[it.id]
            if not (line.received_qty or line.delivered_qty):
                if line.product_id != it.product_id:
                    line.kit_id = None  # another product: no longer that kit's part
                line.product_id = it.product_id
            line.description, line.quantity, line.unit_cost = it.description, it.quantity, it.unit_cost or 0.0
            line.stock_qty = it.stock_qty if line.product_id else 0
        else:
            po.items.append(models.PurchaseOrderItem(
                product_id=it.product_id, description=it.description, quantity=it.quantity,
                unit_cost=it.unit_cost or 0.0, received_qty=0, delivered_qty=0,
                stock_qty=it.stock_qty if it.product_id else 0))
    db.flush()
    _restage(po)
    detail = None if po.status == old_stage else f"now {po.status}"
    log_activity(db, current.username, "order", po.id, _label(po), "updated", detail)
    db.commit()
    db.refresh(po)
    return po


@router.post("/{order_id}/status/{action}", response_model=schemas.PurchaseOrderOut)
def quick_status(order_id: int, action: str, db: Session = Depends(get_db),
                 current: models.User = Depends(auth.get_current_user)):
    """One-click steps: place (sets today's order date), cancel, reopen."""
    po = _get(db, order_id)
    old = po.status
    if action == "ordered":
        po.order_date = po.order_date or datetime.utcnow()
    elif action == "cancelled":
        if po.qty_received:
            raise HTTPException(status_code=400, detail="Goods have already been received on this order, so it can't be cancelled.")
        po.status = "cancelled"
    elif action == "reopen":
        if po.status == "cancelled":
            po.status = "draft"
    else:
        raise HTTPException(status_code=400, detail="Unknown action")
    if po.status != "cancelled":
        _restage(po)
    log_activity(db, current.username, "order", po.id, _label(po), "status_changed",
                 f"{old} → {po.status}" if old != po.status else po.status)
    db.commit()
    db.refresh(po)
    return po


# ---------- goods in / goods out ----------

def _apply_lines(po, lines, field, cap_field=None):
    items = {i.id: i for i in po.items}
    done = []
    for rl in lines:
        if rl.quantity == 0:
            continue
        line = items.get(rl.item_id)
        if not line:
            raise HTTPException(status_code=400, detail="That line isn't on this order.")
        limit = (getattr(line, cap_field) or 0) if cap_field else line.quantity
        if field == "delivered_qty":  # the stock part never goes to the project
            limit = min(limit, line.site_qty)
        remaining = limit - (getattr(line, field) or 0)
        if rl.quantity < 0 or rl.quantity > remaining:
            raise HTTPException(status_code=400, detail=f"Only {max(0, remaining)} left on one of the lines.")
        done.append((line, rl.quantity))
    if not done:
        raise HTTPException(status_code=400, detail="Enter a quantity on at least one line.")
    return done


@router.post("/{order_id}/receive", response_model=schemas.PurchaseOrderOut)
def receive(order_id: int, payload: schemas.ReceiveIn, db: Session = Depends(get_db),
            current: models.User = Depends(auth.get_current_user)):
    """Goods arrived at our warehouse. Product lines are booked into stock;
    other lines are just ticked off."""
    po = _get(db, order_id)
    if po.status == "cancelled":
        raise HTTPException(status_code=400, detail="This order is cancelled.")
    done = _apply_lines(po, payload.lines, "received_qty")
    warehouse = db.query(models.Warehouse).get(payload.warehouse_id) if payload.warehouse_id else None
    if any(line.product_id for line, _ in done) and not warehouse:
        raise HTTPException(status_code=400, detail="Choose the warehouse the goods went into.")
    for line, qty in done:
        line.received_qty = (line.received_qty or 0) + qty
        if line.product_id:
            db.add(models.StockMovement(
                product_id=line.product_id, warehouse_id=warehouse.id,
                movement_type=models.MovementType.in_, quantity=qty,
                reference=f"{po.po_number} · {po.supplier}"[:255], notes=payload.notes))
    db.flush()
    po.order_date = po.order_date or datetime.utcnow()
    if po.qty_received >= po.qty_ordered:
        po.received_date = datetime.utcnow()
    _restage(po)
    total = sum(q for _, q in done)
    log_activity(db, current.username, "order", po.id, _label(po), "received",
                 f"{total} received" + (f" into {warehouse.name}" if warehouse else "")
                 + (" · all received" if po.qty_received >= po.qty_ordered else ""))
    db.commit()
    db.refresh(po)
    return po


@router.post("/{order_id}/deliver", response_model=schemas.PurchaseOrderOut)
def deliver(order_id: int, payload: schemas.DeliverIn, db: Session = Depends(get_db),
            current: models.User = Depends(auth.get_current_user)):
    """Goods handed over to the client / site. Product lines are issued from
    stock to the order's project; other lines are just ticked off. For an
    order the supplier sends straight to site, nothing has to be received
    first."""
    po = _get(db, order_id)
    if po.status == "cancelled":
        raise HTTPException(status_code=400, detail="This order is cancelled.")
    direct = po.ship_mode == "direct"
    done = _apply_lines(po, payload.lines, "delivered_qty", None if direct else "received_qty")
    stock_lines = [(l, q) for l, q in done if l.product_id and not direct]
    warehouse = db.query(models.Warehouse).get(payload.warehouse_id) if payload.warehouse_id else None
    if stock_lines and not warehouse:
        raise HTTPException(status_code=400, detail="Choose the warehouse the goods go out from.")
    for line, qty in stock_lines:
        available = workflow.on_hand(db, line.product_id, warehouse.id)
        if qty > available:
            prod = db.query(models.Product).get(line.product_id)
            raise HTTPException(status_code=400, detail=f"Only {available} of {prod.sku if prod else 'that product'} in {warehouse.name}.")
    ref = " · ".join(filter(None, [po.po_number, payload.delivery_note and f"DN {payload.delivery_note}"]))
    for line, qty in done:
        line.delivered_qty = (line.delivered_qty or 0) + qty
    for line, qty in stock_lines:
        db.add(models.StockMovement(
            product_id=line.product_id, warehouse_id=warehouse.id, project_id=po.project_id,
            movement_type=models.MovementType.out, quantity=qty, reference=ref[:255],
            notes=f"Delivered to {payload.delivered_to}" if payload.delivered_to else None))
    if payload.delivery_note:
        po.delivery_note = payload.delivery_note.strip()[:120]
    if payload.delivered_to:
        po.delivered_to = payload.delivered_to.strip()[:255]
    db.flush()
    if po.qty_delivered >= po.qty_for_site and (direct or po.qty_received >= po.qty_ordered):
        po.delivered_date = payload.date or datetime.utcnow()
    _restage(po)
    if po.project is not None and stock_lines:
        workflow.check_delivery_complete(db, po.project, current.username)
    total = sum(q for _, q in done)
    log_activity(db, current.username, "order", po.id, _label(po), "delivered",
                 f"{total} delivered to client" + (f" · DN {payload.delivery_note}" if payload.delivery_note else "")
                 + (" · all delivered" if po.status == "delivered" else ""))
    db.commit()
    db.refresh(po)
    return po


@router.delete("/{order_id}", status_code=204)
def delete_order(order_id: int, db: Session = Depends(get_db),
                 current: models.User = Depends(auth.get_current_user)):
    po = _get(db, order_id)
    if po.qty_received or po.qty_delivered:
        raise HTTPException(status_code=400, detail="Goods have been received on this order, so it's kept for the record.")
    log_activity(db, current.username, "order", po.id, _label(po), "deleted")
    doc = po.supplier_doc_path
    db.delete(po)
    db.commit()
    if doc:
        try:
            import os as _os
            _os.remove(doc)
        except OSError:
            pass
    return None


# ---------- The client's purchase order, kept with the project ----------
# Files live in private_uploads/client_po/<project id>/ - outside app/static, so
# they are never public; they are opened with a download token.
import os
import uuid
from pathlib import Path

from fastapi import File, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

CLIENT_PO_DIR = Path("private_uploads/client_po")
CLIENT_PO_TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
CLIENT_PO_MAX = 20 * 1024 * 1024

download_router = APIRouter(prefix="/orders", tags=["Supplier orders (download)"])


def _po_info(p, files):
    return {"project_id": p.id, "number": p.client_po_number or "",
            "date": p.client_po_date.date().isoformat() if p.client_po_date else None,
            "files": [{"id": f.id, "filename": f.filename, "size": f.size,
                       "uploaded_at": f.uploaded_at.isoformat() if f.uploaded_at else None} for f in files]}


def _project(db, project_id):
    p = db.get(models.Project, project_id)
    if not p:
        raise HTTPException(status_code=404, detail="Project not found")
    return p


@router.get("/client-po/all")
def client_pos(db: Session = Depends(get_db)):
    """The client PO of every project that has one: {project_id: {number, date, files}}."""
    files = {}
    for f in db.query(models.ClientPoFile).order_by(models.ClientPoFile.id).all():
        files.setdefault(f.project_id, []).append(f)
    out = {}
    for p in db.query(models.Project).filter(
            (models.Project.client_po_number.isnot(None)) | (models.Project.client_po_date.isnot(None))
            | (models.Project.id.in_(list(files) or [0]))).all():
        if p.client_po_number or p.client_po_date or files.get(p.id):
            out[p.id] = _po_info(p, files.get(p.id, []))
    return out


@router.get("/client-po/{project_id}")
def client_po(project_id: int, db: Session = Depends(get_db)):
    p = _project(db, project_id)
    files = db.query(models.ClientPoFile).filter_by(project_id=p.id).order_by(models.ClientPoFile.id).all()
    return _po_info(p, files)


class ClientPoIn(BaseModel):
    number: str = ""
    date: Optional[str] = None


@router.put("/client-po/{project_id}")
def save_client_po(project_id: int, payload: ClientPoIn, db: Session = Depends(get_db),
                   current: models.User = Depends(auth.get_current_user)):
    p = _project(db, project_id)
    p.client_po_number = " ".join((payload.number or "").split())[:80] or None
    try:
        p.client_po_date = datetime.fromisoformat(payload.date[:10]) if payload.date else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Date must be YYYY-MM-DD")
    log_activity(db, current.username, "project", p.id, f"{p.project_number} — {p.name}", "updated",
                 f"client PO {p.client_po_number or '(no number)'}")
    db.commit()
    return client_po(project_id, db)


@router.post("/client-po/{project_id}/files")
def add_client_po_file(project_id: int, file: UploadFile = File(...), db: Session = Depends(get_db),
                       current: models.User = Depends(auth.get_current_user)):
    p = _project(db, project_id)
    name = os.path.basename(file.filename or "client-po.pdf").strip() or "client-po.pdf"
    ext = os.path.splitext(name)[1].lower()
    if ext not in CLIENT_PO_TYPES:
        raise HTTPException(status_code=400, detail="Attach a PDF, JPG or PNG")
    data = file.file.read(CLIENT_PO_MAX + 1)
    if len(data) > CLIENT_PO_MAX:
        raise HTTPException(status_code=413, detail="That file is over 20 MB")
    if not data:
        raise HTTPException(status_code=400, detail="That file is empty")
    head = data[:8]
    ok = (ext == ".pdf" and head.startswith(b"%PDF")) or (ext in (".jpg", ".jpeg") and head[:3] == b"\xff\xd8\xff") \
        or (ext == ".png" and head == b"\x89PNG\r\n\x1a\n")
    if not ok:
        raise HTTPException(status_code=400, detail="That file isn't a real PDF / JPG / PNG")
    folder = CLIENT_PO_DIR / str(p.id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex[:12]}{ext}"
    path.write_bytes(data)
    f = models.ClientPoFile(project_id=p.id, filename=name[:255], path=str(path), size=len(data),
                            uploaded_by=current.username)
    db.add(f)
    log_activity(db, current.username, "project", p.id, f"{p.project_number} — {p.name}", "updated",
                 f"client PO file attached: {name}")
    db.commit()
    return client_po(project_id, db)


@router.delete("/client-po/files/{file_id}")
def delete_client_po_file(file_id: int, db: Session = Depends(get_db),
                          current: models.User = Depends(auth.get_current_user)):
    f = db.get(models.ClientPoFile, file_id)
    if not f:
        raise HTTPException(status_code=404, detail="File not found")
    p = _project(db, f.project_id)
    try:
        os.remove(f.path)
    except OSError:
        pass
    log_activity(db, current.username, "project", p.id, f"{p.project_number} — {p.name}", "updated",
                 f"client PO file removed: {f.filename}")
    db.delete(f)
    db.commit()
    return client_po(p.id, db)


@download_router.get("/client-po/files/{file_id}")
def open_client_po_file(file_id: int, token: str = Query(...), db: Session = Depends(get_db)):
    """Open a client PO file in the browser (signed-in users only, via a download token)."""
    auth.get_download_user_from_token(token, db)
    f = db.get(models.ClientPoFile, file_id)
    if not f or not os.path.exists(f.path):
        raise HTTPException(status_code=404, detail="File not found")
    ext = os.path.splitext(f.path)[1].lower()
    return FileResponse(f.path, media_type=CLIENT_PO_TYPES.get(ext, "application/octet-stream"),
                        filename=f.filename, content_disposition_type="inline")


# ---------- the supplier's order confirmation / invoice ----------
SUPPLIER_DOC_DIR = Path("private_uploads/supplier_docs")
_STOPW = {"the", "and", "with", "for", "of", "in", "to", "pcs", "nos", "pc", "no", "x", "mm", "w", "v", "k"}


def _norm(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _words(s):
    return {w for w in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", (s or "").lower()) if len(w) > 1 and w not in _STOPW}


def _item_key(li):
    return ("p", li.product_id) if li.product_id else ("t", (li.description or "").lower())


def _doc_proposal(db, po, res):
    """Each line of the supplier's document, matched to a line of this order
    (or a product), with how much of it is the project's and how much is extra
    for stock. The project's share is what its accepted quotations still need
    plus what this order already carries for it."""
    from app.routers.products import _bill_code, _bill_match
    items = list(po.items)
    need = {}
    if po.project_id:
        quotes = db.query(models.Quotation).filter(models.Quotation.project_id == po.project_id,
                                                   models.Quotation.status == models.DocStatus.accepted).all()
        for q in quotes:
            for r in coverage(db, q):
                need[r["key"]] = need.get(r["key"], 0) + r["missing"]
        for li in items:
            need[_item_key(li)] = need.get(_item_key(li), 0) + li.site_qty
    products = {p.id: p for p in db.query(models.Product).all()}
    codes = {}
    for p in products.values():
        for c in (p.sku, _bill_code(p.spec_summary)):
            if _norm(c):
                codes.setdefault(_norm(c), p)
    used, lines = set(), []
    for ln in res["lines"]:
        code, text = _norm(ln["code"]), ln["description"]
        hit, how, prod = None, "", None
        # 1. the supplier's code is on one of this order's lines
        for li in items:
            if li.id in used:
                continue
            p = products.get(li.product_id)
            hay = _norm(" ".join(filter(None, [li.description, p and p.sku, p and p.spec_summary])))
            if code and len(code) >= 4 and code in hay:
                hit, how = li, "code"
                break
        # 2. the same words as one of this order's lines
        if not hit:
            dw = _words(text + " " + ln["code"])
            best, score = None, 0.0
            for li in items:
                if li.id in used or not dw:
                    continue
                p = products.get(li.product_id)
                lw = _words(" ".join(filter(None, [li.description, p and p.name])))
                sc = len(dw & lw) / max(1, min(len(dw), len(lw)))
                if sc > score:
                    best, score = li, sc
            if best is not None and score >= 0.5:
                hit, how = best, "words"
        if hit:
            used.add(hit.id)
            prod = products.get(hit.product_id)
        else:
            # 3. a product in the list (not on this order yet)
            prod = codes.get(code) if code else None
            prod = prod or _bill_match(db, ln["code"], text, ln["brand"], "")
            if not prod:  # the same words as a product's name (one clear best)
                dw = _words(text)
                scored = sorted(((len(dw & _words(p.name)) / max(1, min(len(dw), len(_words(p.name)))), p.id)
                                 for p in products.values() if p.is_active and dw), reverse=True)
                if scored and scored[0][0] >= 0.6 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
                    prod = products[scored[0][1]]
            how = "product" if prod else ""
        key = ("p", prod.id) if prod else (_item_key(hit) if hit else ("t", text.lower()))
        qty = int(round(ln["qty"] or 0))
        if po.project_id:
            site = min(qty, max(0, need.get(key, 0))) if (prod or hit) else qty
            need[key] = need.get(key, 0) - site
        else:
            site = 0 if prod else qty  # stock order: everything to stock
        if not prod:
            site = qty  # not a stock item: nothing can go to stock
        lines.append({"code": ln["code"], "text": text, "qty": qty, "unit_price": ln["unit_price"],
                      "item_id": hit.id if hit else None, "product_id": prod.id if prod else None,
                      "product": f"{prod.sku} — {prod.name}" if prod else None,
                      "order_text": hit.description if hit else None,
                      "how": how, "site_qty": site, "stock_qty": qty - site})
    left = [{"item_id": li.id, "text": li.description or (products[li.product_id].name if li.product_id in products else ""),
             "quantity": li.quantity, "locked": bool(li.received_qty or li.delivered_qty)}
            for li in items if li.id not in used]
    return {"currency": res["currency"], "brand": res["brand"], "lines": lines, "not_on_doc": left}


@router.post("/{order_id}/supplier-doc")
def upload_supplier_doc(order_id: int, file: UploadFile = File(...), db: Session = Depends(get_db),
                        current: models.User = Depends(auth.get_current_user)):
    """Keep the supplier's confirmation / invoice PDF on the order and read its
    lines. Nothing on the order changes until the lines are saved."""
    from app import bill_read
    po = _get(db, order_id)
    name = os.path.basename(file.filename or "supplier.pdf").strip() or "supplier.pdf"
    data = file.file.read(CLIENT_PO_MAX + 1)
    if len(data) > CLIENT_PO_MAX:
        raise HTTPException(status_code=413, detail="That file is over 20 MB")
    if not data.lstrip()[:5].startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Attach the supplier's PDF")
    try:
        res = bill_read.read(data, name)
    except Exception:
        res = {"currency": po.currency or "AED", "brand": "", "lines": []}
    SUPPLIER_DOC_DIR.mkdir(parents=True, exist_ok=True)
    path = SUPPLIER_DOC_DIR / f"{po.id}_{uuid.uuid4().hex[:12]}.pdf"
    path.write_bytes(data)
    if po.supplier_doc_path and po.supplier_doc_path != str(path):
        try:
            os.remove(po.supplier_doc_path)
        except OSError:
            pass
    po.supplier_doc_name, po.supplier_doc_path = name[:255], str(path)
    log_activity(db, current.username, "order", po.id, _label(po), "updated",
                 f"supplier document attached: {name} · {len(res['lines'])} line{'s' if len(res['lines']) != 1 else ''} read")
    db.commit()
    out = _doc_proposal(db, po, res)
    out["filename"] = po.supplier_doc_name
    return out


@download_router.get("/{order_id}/supplier-doc")
def open_supplier_doc(order_id: int, token: str = Query(...), db: Session = Depends(get_db)):
    """Open the supplier's document in the browser (signed-in users only, via a download token)."""
    auth.get_download_user_from_token(token, db)
    po = db.get(models.PurchaseOrder, order_id)
    if not po or not po.supplier_doc_path or not os.path.exists(po.supplier_doc_path):
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(po.supplier_doc_path, media_type="application/pdf",
                        filename=po.supplier_doc_name or "supplier.pdf", content_disposition_type="inline")
