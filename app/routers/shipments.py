"""Shipments: freight, customs and clearance entered once and split between the
supplier orders (and so the projects) in the consignment. Dates and tracking
entered here go onto every order in it, so staff type them once."""
import re
from datetime import datetime
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import auth, costing, fx, models
from app.database import get_db
from app.routers.orders import _restage
from app.utils import log_activity

router = APIRouter(prefix="/shipments", tags=["Shipments"], dependencies=[Depends(auth.get_current_user)])

TEXT = ["forwarder", "tracking_no", "freight_ref", "customs_ref", "other_note", "notes"]
DATES = ["dispatch_date", "expected_date", "arrived_date", "cleared_date"]
COSTS = ["freight_cost", "customs_cost", "clearance_cost", "duty_pct", "split_by", "other_value", "other_weight"]
TO_ORDERS = ["forwarder", "tracking_no", "customs_ref"] + DATES


class ShipOrder(BaseModel):
    id: int
    weight: Optional[float] = Field(None, ge=0)


class ShipmentIn(BaseModel):
    forwarder: Optional[str] = Field(None, max_length=255)
    tracking_no: Optional[str] = Field(None, max_length=120)
    freight_ref: Optional[str] = Field(None, max_length=120)
    customs_ref: Optional[str] = Field(None, max_length=120)
    dispatch_date: Optional[datetime] = None
    expected_date: Optional[datetime] = None
    arrived_date: Optional[datetime] = None
    cleared_date: Optional[datetime] = None
    freight_cost: Optional[float] = Field(None, ge=0)
    customs_cost: Optional[float] = Field(None, ge=0)
    clearance_cost: Optional[float] = Field(None, ge=0)
    duty_pct: float = Field(5.0, ge=0, le=100)
    split_by: Literal["value", "weight"] = "value"
    other_value: float = Field(0.0, ge=0)
    other_weight: float = Field(0.0, ge=0)
    other_note: Optional[str] = Field(None, max_length=255)
    notes: Optional[str] = None
    orders: List[ShipOrder]


def _next_number(db):
    highest = 0
    for (num,) in db.query(models.Shipment.shipment_number).all():
        m = re.match(r"SHP-(\d+)", num or "")
        highest = max(highest, int(m.group(1))) if m else highest
    return f"SHP-{highest + 1:05d}"


def _out(sh, rates):
    split = costing.split_shipment(sh, rates)
    stage = next((n for a, n in (("cleared_date", "cleared"), ("arrived_date", "arrived"), ("dispatch_date", "shipped"))
                  if getattr(sh, a)), "ready")
    live = [o for o in sh.orders if o.status != "cancelled"]
    if live and all(o.status in ("received", "delivered") for o in live):
        stage = "received"  # it's in our warehouse, whatever dates were left out
    late = bool(stage in ("ready", "shipped") and sh.expected_date and sh.expected_date.date() < datetime.utcnow().date())
    r2 = lambda v: None if v is None else round(v, 2)  # noqa: E731
    projects = {}
    orders = []
    for o in sh.orders:
        s = split["orders"].get(o.id, {"goods": 0, "customs": 0, "carriage": 0, "total": 0})
        name = o.project.name if o.project else "Stock (no project)"
        projects[name] = projects.get(name, 0) + s["total"]
        orders.append({"id": o.id, "po_number": o.po_number, "supplier": o.supplier, "supplier_ref": o.supplier_ref,
                       "status": o.status, "project_id": o.project_id, "project": name, "weight": o.ship_weight,
                       "currency": o.currency or "AED", "value": o.total,
                       "goods": r2(s["goods"]), "customs": r2(s["customs"]), "carriage": r2(s["carriage"]), "share": r2(s["total"])})
    if split["other"]["goods"] or split["other"]["total"]:
        n = sh.other_note or "Other goods"
        projects[n] = projects.get(n, 0) + split["other"]["total"]
    return {"id": sh.id, "shipment_number": sh.shipment_number, "stage": stage, "late": late,
            **{k: getattr(sh, k) for k in TEXT + DATES + COSTS},
            "orders": orders, "projects": [{"name": k, "share": round(v, 2)} for k, v in projects.items()],
            "goods": r2(split["goods"]), "customs": r2(split["customs"]), "customs_estimated": split["customs_estimated"],
            "carriage": r2(split["carriage"]), "total": r2(split["total"]),
            "other_share": r2(split["other"]["total"]), "warnings": split["warnings"]}


def _get(db, shipment_id):
    sh = db.get(models.Shipment, shipment_id)
    if not sh:
        raise HTTPException(status_code=404, detail="Shipment not found")
    return sh


def _save(db, sh, payload):
    ids = [o.id for o in payload.orders]
    if not ids:
        raise HTTPException(status_code=400, detail="Tick at least one order in this shipment.")
    if len(set(ids)) != len(ids):
        raise HTTPException(status_code=400, detail="An order is listed twice.")
    found = {o.id: o for o in db.query(models.PurchaseOrder).filter(models.PurchaseOrder.id.in_(ids)).all()}
    if len(found) != len(ids):
        raise HTTPException(status_code=404, detail="One of the orders no longer exists.")
    for o in found.values():
        if o.status == "cancelled" and o.shipment_id != sh.id:
            raise HTTPException(status_code=400, detail=f"{o.po_number} is cancelled.")
        if o.shipment_id and o.shipment_id != sh.id:
            raise HTTPException(status_code=400, detail=f"{o.po_number} is already in {o.shipment.shipment_number}.")

    changed = []
    for f in TEXT + DATES + COSTS:
        v = getattr(payload, f)
        if isinstance(v, str):
            v = v.strip() or None
        if f in DATES and v is not None:
            v = v.replace(tzinfo=None)
        if getattr(sh, f) != v:
            changed.append(f)
        setattr(sh, f, v)
    for o in list(sh.orders):
        if o.id not in found:
            o.shipment_id, o.ship_weight = None, None
    for item in payload.orders:
        o = found[item.id]
        joined = o.shipment_id != sh.id
        o.shipment_id, o.ship_weight = sh.id, item.weight
        # Fill the order from the shipment: everything when it joins, afterwards
        # only what changed here, so a correction made on the order itself stays
        for f in TO_ORDERS:
            v = getattr(sh, f)
            if v is not None and (joined or f in changed):
                setattr(o, f, v)
        if o.status != "cancelled":
            _restage(o)
    db.flush()
    db.expire(sh, ["orders"])


@router.get("/")
def list_shipments(db: Session = Depends(get_db)):
    rates = fx.rates(db)
    return [_out(s, rates) for s in db.query(models.Shipment).order_by(models.Shipment.id.desc()).all()]


@router.get("/free-orders")
def free_orders(db: Session = Depends(get_db)):
    """Placed orders from abroad that aren't in a shipment yet."""
    rates = fx.rates(db)
    q = db.query(models.PurchaseOrder).filter(
        models.PurchaseOrder.shipment_id.is_(None), models.PurchaseOrder.status.notin_(("draft", "cancelled")))
    return [{"id": o.id, "po_number": o.po_number, "supplier": o.supplier, "supplier_ref": o.supplier_ref,
             "project": o.project.name if o.project else "Stock (no project)", "status": o.status,
             "currency": o.currency or "AED", "value": o.total, "goods": costing.goods_aed(o, rates),
             "forwarder": o.forwarder, "tracking_no": o.tracking_no}
            for o in q.order_by(models.PurchaseOrder.id.desc()).all() if o.ship_mode not in ("local", "direct")]


@router.post("/", status_code=201)
def create_shipment(payload: ShipmentIn, db: Session = Depends(get_db),
                    current: models.User = Depends(auth.get_current_user)):
    sh = models.Shipment(shipment_number=_next_number(db))
    db.add(sh)
    db.flush()
    _save(db, sh, payload)
    log_activity(db, current.username, "shipment", sh.id, sh.shipment_number, "created",
                 ", ".join(o.po_number for o in sh.orders)[:500])
    db.commit()
    return _out(sh, fx.rates(db))


@router.put("/{shipment_id}")
def update_shipment(shipment_id: int, payload: ShipmentIn, db: Session = Depends(get_db),
                    current: models.User = Depends(auth.get_current_user)):
    sh = _get(db, shipment_id)
    _save(db, sh, payload)
    log_activity(db, current.username, "shipment", sh.id, sh.shipment_number, "updated",
                 ", ".join(o.po_number for o in sh.orders)[:500])
    db.commit()
    return _out(sh, fx.rates(db))


@router.delete("/{shipment_id}", status_code=204)
def delete_shipment(shipment_id: int, db: Session = Depends(get_db),
                    current: models.User = Depends(auth.get_current_user)):
    """The orders stay, with their dates; only the shared costs go."""
    sh = _get(db, shipment_id)
    for o in list(sh.orders):
        o.shipment_id, o.ship_weight = None, None
    log_activity(db, current.username, "shipment", sh.id, sh.shipment_number, "deleted")
    db.flush()
    db.delete(sh)
    db.commit()
