"""Costing sheet of a quotation, made in the app (admin only).

One row per quote line, the way the Excel costing sheet works:

    supplier price x rate          = cost in AED
    + shipping %                   = landed cost  (the line's unit cost)
    landed / (1 - target margin %) = suggested selling price

The selling price is typed (or the suggestion taken). Saving writes the costs,
supplier and price back onto the quotation lines. An accepted quotation is
locked for prices; its costs can still be filled in.
"""
import io
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import auth, fx, models
from app.database import get_db
from app.utils import log_activity

router = APIRouter(prefix="/quote-costing", tags=["Quote costing"])

SHIP_PCT = 20.0       # shipping on top of the supplier price, as in the costing sheets
TARGET_MARGIN = 50.0  # landed / 0.5


def _quote(db, qid):
    q = db.get(models.Quotation, qid)
    if not q:
        raise HTTPException(status_code=404, detail="Quotation not found")
    return q


def _name(it):
    if it.product is not None:
        return it.product.name
    first = (it.description or "").strip().split("\n")[0]
    return first[:120] or "Item"


def landed(sp, rate, ship):
    return round((sp or 0.0) * (rate or 0.0) * (1 + (ship or 0.0) / 100), 4)


def _rate(it, cur, rate_map, ship):
    """The line's own rate; else the one its saved cost implies (a costing sheet
    upload keeps its exact cost); else today's rate from Settings."""
    if cur == "AED":
        return 1.0
    if it.fx_rate is not None:
        return it.fx_rate
    if it.supplier_price and it.unit_cost:
        return round(it.unit_cost / (it.supplier_price * (1 + ship / 100)), 4)
    return rate_map.get(cur) if cur else None


def _row(it, rate_map):
    cur = (it.supplier_currency or "").upper() or None
    ship = it.ship_pct if it.ship_pct is not None else SHIP_PCT
    return {
        "id": it.id, "type_code": it.type_code or "", "section": it.section or "",
        "name": _name(it), "sku": it.product.sku if it.product is not None else "",
        "product_id": it.product_id, "qty": it.quantity, "unit": it.unit or (it.product.unit if it.product is not None else "") or "pcs",
        "supplier": it.supplier or (it.product.supplier if it.product is not None else "") or "",
        "supplier_ref": it.supplier_ref or (it.product.factory_ref if it.product is not None else "") or "",
        "supplier_price": it.supplier_price, "supplier_currency": cur,
        "fx_rate": _rate(it, cur, rate_map, ship),
        "ship_pct": ship,
        "target_margin": it.target_margin if it.target_margin is not None else TARGET_MARGIN,
        "unit_cost": it.unit_cost or 0.0, "unit_price": it.unit_price or 0.0, "discount_pct": it.discount_pct or 0.0,
    }


def _out(db, q):
    rate_map = fx.rates(db)
    return {
        "quotation": {"id": q.id, "number": q.quote_number, "status": q.status.value if q.status else "draft",
                      "currency": q.currency or "AED", "freight": q.freight_charges or 0.0,
                      "locked": q.status == models.DocStatus.accepted},
        "project": {"id": q.project.id, "name": q.project.name} if q.project else None,
        "customer": q.customer.name if q.customer else "",
        "rates": {c: rate_map.get(c) for c in fx.CURRENCIES},
        "defaults": {"ship_pct": SHIP_PCT, "target_margin": TARGET_MARGIN},
        "lines": [_row(it, rate_map) for it in q.items],
    }


@router.get("/last/{product_id}")
def last_used(product_id: int, db: Session = Depends(get_db), user: models.User = Depends(auth.require_admin)):
    """The latest quotation line of this product that has a cost or a price: used on a new
    costing-sheet line when the product itself has no cost / price saved."""
    it = (db.query(models.QuotationItem).join(models.Quotation)
          .filter(models.QuotationItem.product_id == product_id)
          .filter((models.QuotationItem.unit_cost > 0) | (models.QuotationItem.unit_price > 0))
          .order_by(models.Quotation.created_at.desc(), models.QuotationItem.id.desc()).first())
    if not it:
        return None
    return {"quote": it.quotation.quote_number, "supplier": it.supplier, "supplier_price": it.supplier_price,
            "supplier_currency": it.supplier_currency, "fx_rate": it.fx_rate, "ship_pct": it.ship_pct,
            "unit_cost": it.unit_cost or 0.0, "unit_price": it.unit_price or 0.0}


@router.get("/{qid}")
def get_sheet(qid: int, db: Session = Depends(get_db), user: models.User = Depends(auth.require_admin)):
    return _out(db, _quote(db, qid))


class NewSheetIn(BaseModel):
    project_id: Optional[int] = None
    new_name: str = ""
    new_client: str = ""
    new_category: str = "retail"


@router.post("/new")
def new_sheet(payload: NewSheetIn, db: Session = Depends(get_db), user: models.User = Depends(auth.require_admin)):
    """Start a costing sheet: an existing project opens its quotation's sheet (or gets a
    new draft quotation); a new project is made with a new draft quotation."""
    from app import workflow
    from app.routers.costing import _new_project
    from app.routers.quotations import VALIDITY_DAYS, _fill_division_category, _next_quote_number
    if payload.project_id:
        project = db.get(models.Project, payload.project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        gov = workflow.governing_quotation(project)
        if gov is not None:
            return {"quotation_id": gov.id, "created": False}
    else:
        project, _ = _new_project(db, payload.new_name, payload.new_client, payload.new_category, user.username)
    q = models.Quotation(quote_number=_next_quote_number(db), customer_id=project.customer_id,
                         valid_until=datetime.utcnow() + timedelta(days=VALIDITY_DAYS))
    q.project = project
    _fill_division_category(q, project, project.customer)
    db.add(q)
    db.flush()
    log_activity(db, user.username, "quotation", q.id, q.quote_number, "created",
                 f"from a costing sheet · {project.project_number}")
    workflow.on_quotation_saved(db, q, user.username, created=True)
    db.commit()
    return {"quotation_id": q.id, "created": True}


class LineIn(BaseModel):
    id: Optional[int] = None          # empty: a new line
    product_id: Optional[int] = None
    name: str = ""
    type_code: str = ""
    qty: Optional[int] = None
    supplier: Optional[str] = None
    supplier_ref: Optional[str] = None   # the factory's name / model, for our reference
    supplier_price: Optional[float] = None
    supplier_currency: Optional[str] = None
    fx_rate: Optional[float] = None
    ship_pct: Optional[float] = None
    target_margin: Optional[float] = None
    unit_cost: Optional[float] = None
    unit_price: Optional[float] = None


class SheetIn(BaseModel):
    lines: List[LineIn]


@router.put("/{qid}")
def save_sheet(qid: int, payload: SheetIn, db: Session = Depends(get_db),
               user: models.User = Depends(auth.require_admin)):
    q = _quote(db, qid)
    locked = q.status == models.DocStatus.accepted
    items = {it.id: it for it in q.items}
    cost_changed = price_changed = added = removed = 0
    keep = {ln.id for ln in payload.lines if ln.id}
    if not locked:  # lines taken off the sheet come off the quotation
        for it in list(q.items):
            if it.id not in keep:
                q.items.remove(it)
                removed += 1
    elif keep != set(items):
        raise HTTPException(status_code=400, detail="This quotation is accepted: lines can't be added or removed")
    if not payload.lines:
        raise HTTPException(status_code=400, detail="Add at least one line")
    for ln in payload.lines:
        if ln.id:
            it = items.get(ln.id)
            if it is None:
                raise HTTPException(status_code=400, detail="A line is no longer on this quotation - reload the page")
        else:
            prod = db.get(models.Product, ln.product_id) if ln.product_id else None
            if ln.product_id and prod is None:
                raise HTTPException(status_code=400, detail="A product on the sheet no longer exists")
            if prod is None and not ln.name.strip():
                raise HTTPException(status_code=400, detail="Each new line needs a product or a name")
            it = models.QuotationItem(product_id=prod.id if prod else None, quantity=1, unit_price=0.0, unit_cost=0.0,
                                      description=(prod.spec_summary if prod else ln.name.strip()) or None)
            q.items.append(it)
            added += 1
        if not locked:
            if ln.qty is not None:
                if ln.qty < 1 or ln.qty > 1_000_000:
                    raise HTTPException(status_code=400, detail=f"{ln.type_code or ln.name or 'A line'}: quantity must be 1 or more")
                it.quantity = ln.qty
            it.type_code = ln.type_code.strip()[:64] or None
        for k, v, lo, hi in (("supplier price", ln.supplier_price, 0, 1e9), ("rate", ln.fx_rate, 0, 1000),
                             ("shipping %", ln.ship_pct, 0, 500), ("target margin %", ln.target_margin, 0, 99),
                             ("landed cost", ln.unit_cost, 0, 1e9), ("price", ln.unit_price, 0, 1e9)):
            if v is not None and not (lo <= v <= hi):
                raise HTTPException(status_code=400, detail=f"{it.type_code or _name(it)}: {k} is out of range")
        cur = (ln.supplier_currency or "").upper() or None
        if cur and cur not in fx.CURRENCIES:
            raise HTTPException(status_code=400, detail=f"Currency must be one of {', '.join(fx.CURRENCIES)}")
        it.supplier = (ln.supplier or "").strip()[:120] or None
        it.supplier_ref = (ln.supplier_ref or "").strip()[:255] or None
        if it.supplier_ref and it.product is not None and not it.product.factory_ref:
            it.product.factory_ref = it.supplier_ref  # first time known: kept on the product too
        it.supplier_currency = cur
        it.supplier_price = ln.supplier_price or None
        it.fx_rate = 1.0 if cur == "AED" else ln.fx_rate
        it.ship_pct = ln.ship_pct
        it.target_margin = ln.target_margin
        cost = landed(it.supplier_price, it.fx_rate, it.ship_pct) if it.supplier_price and it.fx_rate else (ln.unit_cost or 0.0)
        if abs((it.unit_cost or 0.0) - cost) >= 0.005:  # a rate rounded to 4 places leaves the saved cost alone
            it.unit_cost, cost_changed = cost, cost_changed + 1
        if not locked and ln.unit_price is not None and abs((it.unit_price or 0.0) - ln.unit_price) > 0.0005:
            it.unit_price, price_changed = round(ln.unit_price, 2), price_changed + 1
    log_activity(db, user.username, "quotation", q.id, q.quote_number, "costing sheet",
                 f"{cost_changed} costs, {price_changed} prices updated"
                 + (f", {added} lines added" if added else "") + (f", {removed} removed" if removed else ""))
    db.commit()
    db.refresh(q)
    return {**_out(db, q), "cost_changed": cost_changed, "price_changed": price_changed}


@router.get("/{qid}/xlsx")
def export_sheet(qid: int, token: str = Query(...), db: Session = Depends(get_db)):
    """Excel with live formulas, laid out like the costing sheets."""
    user = auth.get_download_user_from_token(token, db)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admins only")
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    q = _quote(db, qid)
    data = _out(db, q)
    wb = Workbook()
    ws = wb.active
    ws.title = "Costing"
    bold = Font(bold=True)
    ws["A1"] = "COSTING SHEET"; ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"{q.quote_number}  ·  {data['project']['name'] if data['project'] else ''}  ·  {data['customer']}"
    ws["A3"] = "Internal - supplier costs. Do not send to the client."; ws["A3"].font = Font(italic=True, color="996600")
    heads = ["LEGEND", "ITEM", "UNIT", "QTY", "SUPPLIER", "SUPPLIER PRICE", "CUR", "RATE", "COST IN AED", "SHIPPING %",
             "SHIPPING", "LANDED COST", "TARGET MARGIN %", "SUGGESTED PRICE", "SELLING PRICE", "DISC %",
             "TOTAL COST", "TOTAL SELLING", "PROFIT", "MARGIN %"]
    hr = 5
    fill = PatternFill("solid", fgColor="EFE9DC")
    thin = Side(style="thin", color="D9D2C3")
    for j, h in enumerate(heads, 1):
        c = ws.cell(row=hr, column=j, value=h)
        c.font, c.fill, c.alignment = bold, fill, Alignment(wrap_text=True, vertical="center")
        c.border = Border(bottom=thin)
    r = hr
    for ln in data["lines"]:
        r += 1
        sp = ln["supplier_price"]
        ws.cell(row=r, column=1, value=ln["type_code"])
        ws.cell(row=r, column=2, value=ln["name"] + (f"\n{ln['sku']}" if ln["sku"] else ""))
        ws.cell(row=r, column=3, value=ln["unit"])
        ws.cell(row=r, column=4, value=ln["qty"])
        ws.cell(row=r, column=5, value=ln["supplier"])
        ws.cell(row=r, column=6, value=sp)
        ws.cell(row=r, column=7, value=ln["supplier_currency"])
        ws.cell(row=r, column=8, value=ln["fx_rate"])
        ws.cell(row=r, column=9, value=f"=F{r}*H{r}" if sp else None)
        ws.cell(row=r, column=10, value=ln["ship_pct"])
        ws.cell(row=r, column=11, value=f"=I{r}*J{r}/100" if sp else None)
        ws.cell(row=r, column=12, value=f"=I{r}+K{r}" if sp and ln["fx_rate"] else ln["unit_cost"])
        ws.cell(row=r, column=13, value=ln["target_margin"])
        ws.cell(row=r, column=14, value=f"=IF(AND(M{r}<100,P{r}<100),L{r}/(1-M{r}/100)/(1-P{r}/100),0)")
        ws.cell(row=r, column=15, value=ln["unit_price"])
        ws.cell(row=r, column=16, value=ln["discount_pct"])
        ws.cell(row=r, column=17, value=f"=D{r}*L{r}")
        ws.cell(row=r, column=18, value=f"=D{r}*O{r}*(1-P{r}/100)")
        ws.cell(row=r, column=19, value=f"=R{r}-Q{r}")
        ws.cell(row=r, column=20, value=f"=IF(R{r}=0,0,S{r}/R{r}*100)")
        ws.cell(row=r, column=2).alignment = Alignment(wrap_text=True, vertical="top")
    last = r
    r += 1
    ws.cell(row=r, column=1, value="TOTAL").font = bold
    for col in ("Q", "R", "S"):
        c = ws[f"{col}{r}"]; c.value = f"=SUM({col}{hr + 1}:{col}{last})"; c.font = bold
    ws[f"T{r}"] = f"=IF(R{r}=0,0,S{r}/R{r}*100)"; ws[f"T{r}"].font = bold
    money = '#,##0.00'
    for row in ws.iter_rows(min_row=hr + 1, max_row=r):
        for c in row:
            if c.column in (6, 9, 11, 12, 14, 15, 17, 18, 19):
                c.number_format = money
            elif c.column in (10, 13, 16, 20):
                c.number_format = '0.0'
            elif c.column == 8:
                c.number_format = '0.000'
    widths = [9, 34, 7, 7, 16, 11, 6, 8, 11, 9, 10, 11, 9, 11, 11, 7, 12, 13, 12, 9]
    for j, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(j)].width = w
    ws.freeze_panes = ws.cell(row=hr + 1, column=3)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    name = f"Costing {q.quote_number}".replace("/", "-") + ".xlsx"
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
