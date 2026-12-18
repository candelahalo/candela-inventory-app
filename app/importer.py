"""Import a prepared data file (JSON): customers, projects, products, an
accepted quotation, supplier orders and shipments, in one go.

The file is made outside the app (it can hold costs and prices, so it never
goes into the code). preview() does everything in a transaction and rolls it
back, so what it shows is exactly what save() will do. Anything already in
the app is used, not made again: a project by name, a product by SKU or name,
an order by supplier + reference + project, a quotation if the project
already has an accepted one. Running the same file twice adds nothing.
"""
from datetime import datetime

from app import costing, fx, models, workflow
from app.utils import log_activity


class ImportError_(ValueError):
    pass


def _d(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v)[:10])
    except ValueError:
        raise ImportError_(f"Bad date: {v} (use 2026-12-14)")


def _num(v, what):
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ImportError_(f"{what}: {v!r} is not a number")


def _ilike(col, text):
    return col.ilike((text or "").strip())


def _words(t):
    import re
    return re.findall(r"[a-z0-9']+", (t or "").lower())


def _match_projects(db, name):
    """Projects whose name is this name, or contains it / is contained in it word for word."""
    want = _words(name)
    if not want:
        return []
    exact = db.query(models.Project).filter(_ilike(models.Project.name, name)).all()
    if exact:
        return exact
    out = []
    for pr in db.query(models.Project).all():
        have = _words(pr.name)
        if not have:
            continue
        a, b = (have, want) if len(have) <= len(want) else (want, have)
        if any(b[i:i + len(a)] == a for i in range(len(b) - len(a) + 1)):
            out.append(pr)
    return out


def projects_list(raw, filename=""):
    """An Excel list of projects (SL NO, DATE OF RECEIVING, PROJECT NAME,
    ENQUIRY RECEIVED FROM, CONTACT PERSON, DOCS SHARED, PO, STATUS, REMARKS...)
    as import data. Columns are found by their headings."""
    import io
    import re
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    except Exception:
        raise ImportError_("That Excel file can't be opened")
    ws = wb.worksheets[0]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    hdr_i, cols = None, {}
    for i, r in enumerate(rows[:15]):
        names = [re.sub(r"\s+", " ", str(c or "")).strip().upper() for c in r]
        if any("PROJECT" in n for n in names) and any("STATUS" in n or "RECEIV" in n for n in names):
            hdr_i = i
            for j, n in enumerate(names):
                for key, test in (("name", lambda n: "PROJECT" in n and "NAME" in n), ("date", lambda n: "RECEIV" in n and "DATE" in n),
                                  ("company", lambda n: "RECEIVED FROM" in n or n in ("CLIENT", "CUSTOMER", "COMPANY")),
                                  ("contact", lambda n: "CONTACT" in n), ("last", lambda n: "LAST" in n and "DATE" in n),
                                  ("docs", lambda n: n.startswith("DOCS SHARED")), ("pending", lambda n: "PENDING" in n),
                                  ("po", lambda n: n == "PO" or n.startswith("PO ") or n == "CLIENT PO"),
                                  ("status", lambda n: n == "STATUS"), ("remarks", lambda n: "REMARK" in n)):
                    if key not in cols and test(n):
                        cols[key] = j
            break
    if hdr_i is None or "name" not in cols:
        raise ImportError_("No 'PROJECT NAME' column found in the first sheet")
    get = lambda r, k: (r[cols[k]] if k in cols and cols[k] < len(r) else None)

    def day(v):
        if v is None or v == "":
            return None
        if hasattr(v, "strftime"):
            return v.strftime("%Y-%m-%d")
        m = re.match(r"\s*(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", str(v))
        if not m:
            return None
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 2000 if y < 100 else y
        try:
            return datetime(y, mo, d).strftime("%Y-%m-%d")
        except ValueError:
            return None

    def txt(v):
        return re.sub(r"\s+", " ", str(v)).strip() if v not in (None, "") else ""

    customers, projects = {}, []
    for r in rows[hdr_i + 1:]:
        name = txt(get(r, "name"))
        if not name:
            continue
        company, contact = txt(get(r, "company")), txt(get(r, "contact"))
        ckey = (company or contact or "Unknown client").lower()
        if ckey not in customers:
            customers[ckey] = {"key": ckey, "name": contact or company or "Unknown client",
                               "company": company or None, "category": "retail"}
        status, po, docs = txt(get(r, "status")).upper(), txt(get(r, "po")).lower(), txt(get(r, "docs"))
        if status in ("WON", "AWARDED", "APPROVED"):
            stage = "approved"
        elif status in ("LOST", "CANCELLED", "CANCELED"):
            stage = "closed"
        elif re.search(r"quot|proposal|tds", docs, re.I):
            stage = "quoted"
        else:
            stage = "enquiry"
        notes = []
        if contact:
            notes.append(f"Contact: {contact}" + (f" ({company})" if company else ""))
        if day(get(r, "date")):
            notes.append(f"Enquiry received: {day(get(r, 'date'))}")
        if docs:
            notes.append(f"Docs shared{' ' + day(get(r, 'last')) if day(get(r, 'last')) else ''}: {docs}")
        if txt(get(r, "pending")) and txt(get(r, "pending")).lower() not in ("no", "nil", "none", "-"):
            notes.append(f"Pending: {txt(get(r, 'pending'))}")
        if po:
            notes.append(f"Client PO: {'received' if po.startswith('y') else 'not received'}")
        if status:
            notes.append(f"Status in list: {status}")
        if txt(get(r, "remarks")):
            notes.append(f"Remarks: {txt(get(r, 'remarks'))}")
        projects.append({"key": f"p{len(projects)}", "name": name[:255], "match": name, "customer": ckey,
                         "division": "lighting", "category": "retail", "status": stage, "created": day(get(r, "date")),
                         "notes": "\n".join(notes), "rename": True, "soft": True})
    if not projects:
        raise ImportError_("No projects found under the headings")
    return {"title": f"Projects list: {filename or ws.title} ({len(projects)} projects)",
            "notes": ["Projects already in the app are found by name and kept; only a later stage (e.g. WON → Approved) "
                      "and empty notes are filled in.",
                      "WON → Approved. Quotation / proposal / TDS shared → Quoted. Otherwise → Enquiry.",
                      "The client is the 'Enquiry received from' company; the contact person goes on the customer and in the project notes.",
                      "Division Lighting, category Retail."],
            "customers": list(customers.values()), "projects": projects}


def run(db, data, user):
    """Make (or find) everything in the file. Returns what was done, row by row."""
    from app.routers.orders import _next_po_number, _restage
    from app.routers.quotations import _next_quote_number
    from app.routers import shipments as ship_mod

    if not isinstance(data, dict):
        raise ImportError_("The file isn't an import file")
    rows, warnings = [], list(data.get("notes") or [])
    rates = fx.rates(db)
    customers, projects, products, quotes, orders = {}, {}, {}, {}, {}
    touched = []

    def row(kind, action, label, detail=""):
        rows.append({"kind": kind, "action": action, "label": label, "detail": detail})

    # ---- customers
    for c in data.get("customers") or []:
        name = (c.get("name") or "").strip()
        if not name:
            raise ImportError_("A customer has no name")
        cu = db.query(models.Customer).filter(_ilike(models.Customer.company, c.get("company") or name)).first() \
            or db.query(models.Customer).filter(_ilike(models.Customer.name, name)).first() \
            or db.query(models.Customer).filter(_ilike(models.Customer.company, name)).first()
        if cu:
            row("Customer", "existing", cu.company or cu.name)
        else:
            cu = models.Customer(name=name, company=c.get("company") or name, category=c.get("category"))
            db.add(cu)
            db.flush()
            log_activity(db, user, "customer", cu.id, cu.name, "created", "import")
            row("Customer", "create", c.get("company") or name, f"contact {name}" if c.get("company") and c["company"] != name else "")
        customers[c.get("key") or name] = cu

    # ---- projects
    for p in data.get("projects") or []:
        key = p.get("key") or p.get("name")
        match = (p.get("match") or p.get("name") or "").strip()
        found = []
        if p.get("project_number"):
            found = db.query(models.Project).filter(models.Project.project_number == p["project_number"]).all()
        elif match:
            found = _match_projects(db, match)
        if len(found) > 1:
            if p.get("soft"):  # from a list: flag it and go on with the rest
                row("Project", "check", p["name"], "matches more than one project in the app: "
                    + ", ".join(f"{x.project_number} {x.name}" for x in found) + " — not imported, fix by hand")
                continue
            raise ImportError_(f"More than one project matches '{match}': "
                               + ", ".join(f"{x.project_number} {x.name}" for x in found)
                               + ". Put the right project_number in the file.")
        if found:
            pr = found[0]
            changes = []
            new_name = (p.get("name") or "").strip()
            if p.get("rename") and new_name and new_name.lower() != pr.name.lower() and pr.name.lower() in new_name.lower():
                changes.append(f"renamed from '{pr.name}'")
                pr.name = new_name[:255]
            if p.get("status"):
                order = [x.value for x in models.ProjectStatus]
                st = models.ProjectStatus(p["status"])
                if order.index(st.value) > order.index(pr.status.value):
                    changes.append(f"stage {pr.status.value} → {st.value}")
                    pr.status = st
                    pr.status_history.append(models.ProjectStatusHistory(status=st, notes="Stage from the projects list (import)"))
            if p.get("notes") and not (pr.notes or "").strip():
                pr.notes = p["notes"]
                changes.append("notes added")
            if changes:
                log_activity(db, user, "project", pr.id, f"{pr.project_number} — {pr.name}", "updated", "import: " + ", ".join(changes))
            row("Project", "update" if changes else "existing", f"{pr.project_number} {pr.name}",
                ", ".join(changes) if changes else "kept as it is")
        else:
            cu = customers.get(p.get("customer"))
            if not cu:
                raise ImportError_(f"Project '{p.get('name')}' needs a customer")
            st = models.ProjectStatus(p.get("status") or "enquiry")
            pr = models.Project(project_number=workflow.next_project_number(db), name=p["name"], customer_id=cu.id,
                                division=p.get("division"), category=p.get("category"), notes=p.get("notes"), status=st)
            if p.get("created"):
                pr.created_at = _d(p["created"])
            db.add(pr)
            db.flush()
            h = models.ProjectStatusHistory(status=st, notes="Project created (import)")
            if p.get("created") and hasattr(h, "changed_at"):
                h.changed_at = _d(p["created"])
            pr.status_history.append(h)
            log_activity(db, user, "project", pr.id, f"{pr.project_number} — {pr.name}", "created", "import")
            row("Project", "create", f"{pr.project_number} {pr.name}",
                f"customer {cu.company or cu.name} · {st.value}" + (f" · enquiry {p['created']}" if p.get("created") else ""))
        projects[key] = pr
        touched.append(pr)

    # ---- products
    for p in data.get("products") or []:
        sku, name = (p.get("sku") or "").strip(), (p.get("name") or "").strip()
        if not name:
            raise ImportError_("A product has no name")
        pr = (db.query(models.Product).filter(_ilike(models.Product.sku, sku)).first() if sku else None) \
            or db.query(models.Product).filter(_ilike(models.Product.name, name)).first()
        if pr:
            row("Product", "existing", f"{pr.sku or ''} {pr.name}".strip())
        else:
            pr = models.Product(sku=sku or None, name=name, category=p.get("category"), brand=p.get("brand"),
                                supplier=p.get("supplier"), unit=p.get("unit") or "pcs",
                                cost_currency=(p.get("cost_currency") or "AED").upper(),
                                cost_amount=p.get("cost_amount"), landed_pct=0.0,
                                selling_price=p.get("selling_price") or 0.0, spec_summary=p.get("spec"),
                                no_datasheet=bool(p.get("no_datasheet")), is_active=True)
            if pr.cost_amount is None:
                pr.cost_amount = p.get("cost_price") or 0.0
                pr.cost_currency = "AED"
            try:
                fx.apply_cost(pr, rates)
            except Exception:
                pr.cost_price = p.get("cost_price") or 0.0
            db.add(pr)
            db.flush()
            log_activity(db, user, "product", pr.id, f"{pr.sku} — {pr.name}", "created", "import")
            row("Product", "create", f"{sku} {name}".strip(),
                f"{p.get('category') or ''}{' · ' + p['brand'] if p.get('brand') else ''}")
        products[p.get("key") or sku or name] = pr

    def prod(ref):
        if not ref:
            return None
        if ref not in products:
            raise ImportError_(f"Unknown product '{ref}' in the file")
        return products[ref]

    # ---- quotations (only if the project has no accepted one)
    for q in data.get("quotations") or []:
        pr = projects.get(q.get("project"))
        if not pr:
            raise ImportError_(f"Quotation for unknown project '{q.get('project')}'")
        have = [x for x in pr.quotations if x.status == models.DocStatus.accepted]
        if have:
            quotes[q.get("key") or pr.id] = have[-1]
            row("Quotation", "existing", f"{have[-1].quote_number} (accepted) on {pr.name}",
                "kept as it is; the file's quotation is not added")
            continue
        qt = models.Quotation(quote_number=_next_quote_number(db), customer_id=pr.customer_id, project_id=pr.id,
                              status=models.DocStatus(q.get("status") or "accepted"),
                              division=pr.division, category=pr.category, currency="AED",
                              subject=q.get("subject"), notes=q.get("notes"),
                              freight_charges=_num(q.get("freight_charges") or 0, "freight"),
                              transportation_charges=str(q.get("transportation_charges", "0")),
                              vat_percent=q.get("vat_percent", 5.0))
        for ln in q.get("lines") or []:
            p = prod(ln.get("product"))
            qt.items.append(models.QuotationItem(
                product_id=p.id if p else None, product=p, type_code=ln.get("type_code"), description=ln.get("description"),
                quantity=int(ln["qty"]), unit_price=_num(ln.get("unit_price"), "unit price"),
                unit_cost=_num(ln.get("unit_cost") or 0, "unit cost"), discount_pct=0.0, unit=ln.get("unit"),
                section=ln.get("section")))
        disc = _num(q.get("discount_amount") or 0, "discount")
        if disc:  # one deduction, taken on the biggest line so the total comes out exact
            big = max(qt.items, key=lambda i: i.quantity * i.unit_price)
            big.discount_pct = disc / (big.quantity * big.unit_price) * 100
        db.add(qt)
        db.flush()
        log_activity(db, user, "quotation", qt.id, qt.quote_number, "created", f"import · {pr.name}")
        row("Quotation", "create", f"{qt.quote_number} ({qt.status.value}) on {pr.name}",
            f"{len(qt.items)} lines · items {qt.gross_total:,.2f} · freight {qt.freight_charges:,.2f} · net {qt.grand_total:,.2f} AED · cost {qt.total_cost:,.2f}")
        quotes[q.get("key") or pr.id] = qt

    # ---- supplier orders
    made_rows = []
    for o in data.get("orders") or []:
        pr = projects.get(o.get("project")) if o.get("project") else None
        if o.get("project") and not pr:
            raise ImportError_(f"Order for unknown project '{o.get('project')}'")
        supplier = (o.get("supplier") or "").strip()
        ref = (o.get("supplier_ref") or "").strip() or None
        ex = None
        if ref:
            ex = db.query(models.PurchaseOrder).filter(_ilike(models.PurchaseOrder.supplier, supplier),
                                                       models.PurchaseOrder.supplier_ref == ref,
                                                       models.PurchaseOrder.project_id == (pr.id if pr else None)).first()
        else:  # no reference: the same supplier, project and lines
            want = sorted((prod(ln.get("product")).id if ln.get("product") else None,
                           "" if ln.get("product") else (ln.get("description") or "").strip().lower(), int(ln["qty"]))
                          for ln in o.get("lines") or [])
            for cand in db.query(models.PurchaseOrder).filter(_ilike(models.PurchaseOrder.supplier, supplier),
                                                              models.PurchaseOrder.project_id == (pr.id if pr else None)).all():
                have = sorted((i.product_id, "" if i.product_id else (i.description or "").strip().lower(), i.quantity)
                              for i in cand.items)
                if have == want:
                    ex = cand
                    break
        if ex:
            orders[o["key"]] = ex
            row("Order", "existing", f"{ex.po_number} {ex.supplier}", f"{ref} · {pr.name if pr else 'stock'}")
            continue
        qt = quotes.get(o.get("quotation")) if o.get("quotation") else None
        po = models.PurchaseOrder(po_number=_next_po_number(db), supplier=supplier, supplier_ref=ref,
                                  project_id=pr.id if pr else None, quotation_id=qt.id if qt else None,
                                  status="draft", currency=(o.get("currency") or "AED").upper(),
                                  exchange_rate=o.get("exchange_rate"), ship_mode=o.get("ship_mode"),
                                  order_date=_d(o.get("order_date")), dispatch_date=_d(o.get("dispatch_date")),
                                  expected_date=_d(o.get("expected_date")), payment_terms=o.get("payment_terms"),
                                  notes=o.get("notes"))
        for ln in o.get("lines") or []:
            p = prod(ln.get("product"))
            qty = int(ln["qty"])
            stock = int(ln.get("stock_qty") or 0)
            if qty <= 0 or not 0 <= stock <= qty:
                raise ImportError_(f"{supplier}: a line has qty {qty} and stock {stock}")
            if stock and not p:
                raise ImportError_(f"{supplier}: a line with spares to stock needs a product")
            po.items.append(models.PurchaseOrderItem(
                product_id=p.id if p else None, product=p,
                description=ln.get("description") or (f"{p.sku} — {p.name}" if p else ""),
                quantity=qty, stock_qty=stock, unit_cost=_num(ln.get("unit_cost") or 0, "unit cost"),
                received_qty=0, delivered_qty=0))
        db.add(po)
        db.flush()
        _restage(po)
        log_activity(db, user, "order", po.id, f"{po.po_number} · {po.supplier}", "created", "import")
        rate = costing.order_rate(po, rates)
        aed = f" = AED {po.total * rate:,.2f}" if rate and po.currency != "AED" else ""
        unpriced = sum(1 for i in po.items if not i.unit_cost)
        row("Order", "create", f"{po.po_number} {po.supplier}",
            f"{pr.name if pr else 'stock'} · {{status}} · {len(po.items)} line{'s' if len(po.items) != 1 else ''}, "
            f"{po.qty_ordered} pcs ({po.qty_ordered - po.qty_for_site} spare) · {po.currency} {po.total:,.2f}{aed}"
            + (f" @ {po.exchange_rate}" if po.exchange_rate else "")
            + (f" · {unpriced} line{'s' if unpriced != 1 else ''} at price 0" if unpriced else ""))
        made_rows.append((rows[-1], po))
        orders[o["key"]] = po

    # ---- shipments
    for s in data.get("shipments") or []:
        pos = []
        for k in s.get("orders") or []:
            if k not in orders:
                raise ImportError_(f"Shipment lists unknown order '{k}'")
            pos.append(orders[k])
        inside = {p.shipment_id for p in pos if p.shipment_id}
        if inside:
            sh = db.get(models.Shipment, inside.pop())
            row("Shipment", "existing", f"{sh.shipment_number}", ", ".join(p.po_number for p in pos) + " already in it")
            continue
        weights = s.get("weights") or {}
        payload = ship_mod.ShipmentIn(
            **{k: s.get(k) for k in ("forwarder", "tracking_no", "freight_ref", "customs_ref", "notes", "other_note")},
            dispatch_date=_d(s.get("dispatch_date")), expected_date=_d(s.get("expected_date")),
            arrived_date=_d(s.get("arrived_date")), cleared_date=_d(s.get("cleared_date")),
            freight_cost=s.get("freight_cost"), customs_cost=s.get("customs_cost"), clearance_cost=s.get("clearance_cost"),
            duty_pct=s.get("duty_pct", 5.0), split_by=s.get("split_by", "value"),
            orders=[ship_mod.ShipOrder(id=p.id, weight=weights.get(k)) for k, p in zip(s.get("orders"), pos)])
        sh = models.Shipment(shipment_number=ship_mod._next_number(db))
        db.add(sh)
        db.flush()
        ship_mod._save(db, sh, payload)
        log_activity(db, user, "shipment", sh.id, sh.shipment_number, "created", "import")
        out = ship_mod._out(sh, rates)
        row("Shipment", "create", f"{sh.shipment_number} {s.get('forwarder') or ''}".strip(),
            f"{', '.join(p.po_number for p in pos)} · goods AED {out['goods']:,.2f} · customs AED {out['customs']:,.2f}"
            f"{' (est. ' + str(sh.duty_pct).rstrip('0').rstrip('.') + '%)' if out['customs_estimated'] else ''}"
            f" · freight {'AED ' + format(sh.freight_cost, ',.2f') if sh.freight_cost is not None else 'not entered'}")

    db.flush()
    for r, po in made_rows:  # the stage once the shipments' dates are on the orders
        r["detail"] = r["detail"].replace("{status}", po.status)
    # what Project costing will show afterwards
    check = []
    for pr in dict.fromkeys(touched):
        if not (data.get("orders") or data.get("quotations")):
            break
        db.refresh(pr)
        c = costing.project_costing(db, pr)
        check.append({"project": f"{pr.project_number} {pr.name}", "quoted": c["net"], "expected_cost": c["expected_cost"],
                      "actual_cost": c["actual_cost"], "shipping": c["shipping"], "forecast_cost": c["forecast_cost"],
                      "forecast_profit": c["forecast_profit"], "warnings": c["warnings"]})
    return {"title": data.get("title") or "Import", "rows": rows, "check": check, "notes": warnings,
            "creates": sum(1 for r in rows if r["action"] in ("create", "update"))}
