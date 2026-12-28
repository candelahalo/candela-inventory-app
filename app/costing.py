"""Actual cost of a project against what its quotation expected.

Goods: each supplier order at the rate paid (or the rate in Settings).
Shipping: a shipment's freight, customs and clearance, split between the orders
in it and any goods that aren't in the app. Customs always follows goods value;
freight and clearance follow value or weight, as chosen on the shipment.
Amounts are in AED without VAT. A cost nobody has entered yet is never counted
as zero in silence: it comes back as a warning, and the forecast uses the
quotation's cost for it.
"""
from collections import OrderedDict

from app import fx, models, workflow

OFF = ("draft", "cancelled")  # drafts aren't ordered yet


def order_rate(po, rates):
    """AED for one unit of the order's currency, or None when it isn't known."""
    cur = (po.currency or "AED").strip().upper()
    if cur in ("AED", "DHS", "DH"):
        return 1.0
    return po.exchange_rate or rates.get(cur)


def goods_aed(po, rates):
    rate = order_rate(po, rates)
    return None if rate is None else po.total * rate


def split_shipment(sh, rates):
    """The shipment's costs and each order's share of them."""
    orders = [o for o in sh.orders if o.status != "cancelled"]
    values = {o.id: goods_aed(o, rates) for o in orders}
    other_v = sh.other_value or 0.0
    total_v = sum(v or 0.0 for v in values.values()) + other_v
    by_weight = sh.split_by == "weight"
    total_w = sum(o.ship_weight or 0.0 for o in orders) + (sh.other_weight or 0.0)

    estimated = sh.customs_cost is None
    customs = round(total_v * (sh.duty_pct or 0.0) / 100, 2) if estimated else sh.customs_cost
    carriage = (sh.freight_cost or 0.0) + (sh.clearance_cost or 0.0)

    warnings = []
    if not orders:
        warnings.append("No orders in this shipment")
    if sh.freight_cost is None:
        warnings.append("Freight not entered")
    if estimated and sh.duty_pct:
        warnings.append(f"Customs estimated at {sh.duty_pct:g}%")
    for o in orders:
        if values[o.id] is None:
            warnings.append(f"No exchange rate for {o.currency} ({o.po_number})")
        elif not values[o.id]:
            warnings.append(f"No prices on {o.po_number}")
        if by_weight and not o.ship_weight:
            warnings.append(f"No weight for {o.po_number}")
    if by_weight and other_v and not sh.other_weight:
        warnings.append("No weight for the other goods")

    def share(value, weight):
        part = (customs * (value or 0.0) / total_v) if total_v else 0.0
        base, total = (weight or 0.0, total_w) if by_weight else (value or 0.0, total_v)
        return part, (carriage * base / total if total else 0.0)

    shares = {}
    for o in orders:
        duty, carry = share(values[o.id], o.ship_weight)
        shares[o.id] = {"goods": values[o.id], "customs": duty, "carriage": carry, "total": duty + carry}
    o_duty, o_carry = share(other_v, sh.other_weight)
    total = customs + carriage
    allocated = sum(s["total"] for s in shares.values()) + o_duty + o_carry
    if total - allocated > 0.01:
        warnings.append("Some cost can't be split yet")
    return {"orders": shares, "other": {"goods": other_v, "total": o_duty + o_carry},
            "goods": total_v, "customs": customs, "customs_estimated": estimated,
            "carriage": carriage, "total": total, "unallocated": max(0.0, total - allocated),
            "warnings": warnings}


def _issued_from_stock(db, project, orders):
    """Products that went to site from general stock: what was issued, less what
    this project's own orders delivered or kept as its spares (already paid for)."""
    net = {}
    for m in project.stock_movements:
        if m.movement_type == models.MovementType.out:
            net[m.product_id] = net.get(m.product_id, 0) + m.quantity
        elif m.movement_type == models.MovementType.in_:
            net[m.product_id] = net.get(m.product_id, 0) - m.quantity
    for po in orders:
        for li in po.items:
            if li.product_id in net:
                delivered = 0 if po.ship_mode == "direct" else (li.delivered_qty or 0)
                net[li.product_id] -= delivered + (li.stock_qty or 0)
    out = []
    for pid, qty in net.items():
        if qty > 0:
            p = db.get(models.Product, pid)
            out.append({"key": ("p", pid), "text": f"{p.sku} — {p.name}" if p else "(removed product)",
                        "qty": qty, "cost": qty * ((p.cost_price if p else 0) or 0.0)})
    return out


def project_costing(db, project, rates=None, shipments=None):
    from app.routers.orders import _cov_key, _item_key, _is_service, _line_text
    rates = rates or fx.rates(db)
    shipments = {} if shipments is None else shipments
    quote = workflow.governing_quotation(project)
    warnings, lines = [], OrderedDict()

    def line(key, text):
        return lines.setdefault(key, {
            "text": text, "sku": "", "product_id": None, "type_code": "", "quoted": False, "service": False, "needed": 0, "site_qty": 0,
            "spare_qty": 0, "from_stock": 0, "expected": 0.0, "selling": 0.0,
            "goods": 0.0, "shipping": 0.0, "spare_cost": 0.0, "unpriced": False})

    if quote:
        for it in quote.items:
            prod = getattr(it, "product", None)
            if prod is not None:  # the product's own name; its code underneath
                text = prod.name
            else:
                text = _line_text(it)
                if it.type_code and text.startswith(it.type_code + " · "):  # the legend has its own column
                    text = text[len(it.type_code) + 3:]
            r = line(_cov_key(it), text)
            if prod is not None:
                r["sku"], r["product_id"] = prod.sku, prod.id
            r["quoted"], r["type_code"] = True, r["type_code"] or it.type_code or ""
            r["service"] = _is_service(it)
            r["needed"] += it.quantity
            r["expected"] += it.line_cost
            r["selling"] += it.line_total
    else:
        warnings.append("No quotation for this project")

    pos = db.query(models.PurchaseOrder).filter(models.PurchaseOrder.project_id == project.id)\
        .order_by(models.PurchaseOrder.id).all()
    live = [p for p in pos if p.status not in OFF]
    orders, spares_total = [], 0.0
    for po in live:
        rate = order_rate(po, rates)
        ship = 0.0
        flags = []
        if rate is None:
            flags.append(f"no {po.currency} exchange rate")
        if po.shipment_id:
            if po.shipment_id not in shipments:
                shipments[po.shipment_id] = split_shipment(po.shipment, rates)
            sp = shipments[po.shipment_id]
            ship = sp["orders"].get(po.id, {}).get("total", 0.0)
            if po.shipment.freight_cost is None:
                flags.append("freight not entered")
            if sp["customs_estimated"] and po.shipment.duty_pct:
                flags.append("customs estimated")
        elif (po.currency or "AED").upper() != "AED" and po.ship_mode not in ("local", "direct"):
            flags.append("not in a shipment, so no freight or customs")
        goods = po.total * (rate or 0.0)
        unpriced = 0
        for li in po.items:
            g = li.quantity * (li.unit_cost or 0.0) * (rate or 0.0)
            # by goods value; an order with no prices yet spreads it by quantity
            s = ship * (g / goods if goods else li.quantity / (po.qty_ordered or 1))
            r = line(_item_key(li), li.description or (li.product.name if li.product else "Item"))
            if li.product_id and not r["product_id"]:
                r["product_id"] = li.product_id
            spare = (li.stock_qty or 0) / li.quantity if li.quantity else 0
            r["site_qty"] += li.site_qty
            r["spare_qty"] += li.stock_qty or 0
            r["goods"] += g
            r["shipping"] += s
            r["spare_cost"] += (g + s) * spare
            # a zero price is only suspicious when the quotation expected a cost
            if (not li.unit_cost or rate is None) and (r["expected"] or not r["quoted"]):
                r["unpriced"] = True
                unpriced += 1
        if unpriced:
            flags.append(f"{unpriced} line{'s' if unpriced > 1 else ''} without a price")
        warnings += [f"{po.po_number} {po.supplier}: {f}" for f in flags]
        orders.append({"id": po.id, "po_number": po.po_number, "supplier": po.supplier, "status": po.status,
                       "currency": po.currency or "AED", "value": po.total, "rate": rate,
                       "rate_from_settings": bool(rate and rate != 1.0 and not po.exchange_rate),
                       "goods": round(goods, 2), "shipping": round(ship, 2), "cost": round(goods + ship, 2),
                       "shipment": po.shipment.shipment_number if po.shipment else None, "flags": flags})

    for s in _issued_from_stock(db, project, live):
        r = line(s["key"], s["text"])
        r["from_stock"] += s["qty"]
        r["goods"] += s["cost"]

    actual = forecast = 0.0
    not_ordered = 0
    for r in lines.values():
        r["actual"] = r["goods"] + r["shipping"]
        spares_total += r["spare_cost"]
        have = r["site_qty"] + r["from_stock"]
        r["missing"] = 0 if r["service"] else max(0, r["needed"] - have)
        unit = r["expected"] / r["needed"] if r["needed"] else 0.0
        to_come = r["missing"] * unit
        if r["service"] and not have:
            to_come = r["expected"]
        if r["unpriced"]:  # ordered, price unknown: the quotation's cost until it's entered
            to_come += max(0.0, min(have, r["needed"]) * unit - r["actual"])
        r["to_come"] = to_come
        r["forecast"] = r["actual"] + to_come
        not_ordered += 1 if r["missing"] else 0
        actual += r["actual"]
        forecast += r["forecast"]

    net = quote.grand_total if quote else 0.0
    expected = quote.total_cost if quote else 0.0
    pct = lambda profit: round(profit / net * 100, 1) if net else None  # noqa: E731
    shipping = sum(o["shipping"] for o in orders)
    if quote and not expected:
        warnings.insert(0, f"{quote.quote_number} has no cost prices, so there is nothing to compare with")
    if quote and quote.status != models.DocStatus.accepted:
        warnings.insert(0, f"{quote.quote_number} is not accepted yet")
    keep = ("text", "sku", "product_id", "type_code", "quoted", "service", "needed", "site_qty", "spare_qty", "from_stock", "missing", "unpriced")
    money = ("selling", "expected", "goods", "shipping", "actual", "spare_cost", "to_come", "forecast")
    return {
        "project": {"id": project.id, "number": project.project_number, "name": project.name,
                    "status": project.status.value, "category": project.category or "",
                    "customer": (project.customer.company or project.customer.name) if project.customer else ""},
        "quotation": {"id": quote.id, "number": quote.quote_number, "status": quote.status.value} if quote else None,
        "net": round(net, 2), "items_total": quote.gross_total if quote else 0.0,
        "freight_charged": round((quote.freight_charges or 0) + quote.transportation_amount, 2) if quote else 0.0,
        "expected_cost": round(expected, 2), "expected_profit": round(net - expected, 2), "expected_pct": pct(net - expected),
        "actual_cost": round(actual, 2), "shipping": round(shipping, 2), "spares": round(spares_total, 2),
        "to_come": round(forecast - actual, 2), "forecast_cost": round(forecast, 2),
        "forecast_profit": round(net - forecast, 2), "forecast_pct": pct(net - forecast),
        "final": bool(quote) and not not_ordered and not warnings and forecast - actual < 0.01,
        "not_ordered": not_ordered, "orders": orders, "warnings": warnings,
        "drafts": [p.po_number for p in pos if p.status == "draft"],
        "lines": [{**{k: r[k] for k in keep}, **{k: round(r[k], 2) for k in money}} for r in lines.values()],
    }
