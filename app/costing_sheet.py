"""Read a project costing sheet (PDF or Excel) into quotation lines.

The sheet's columns, found by their headings: SL NO, TYPE, BRAND, IMAGE,
DESCRIPTION, UNIT, TOTAL QTY, PRICE, TOTAL, BRAND (the supplier and its
reference), USD / EURO (supplier price), COST IN AED, SHIPPING COST, LANDED
COST, SELLING PRICE, TOTAL COST, TOTAL SELLING PRICE, MARGIN, PERCENTAGE.
Below the lines: Gross Total, Air Freight & Customs, Special Discount, Total.

A line with a TYPE (D1, TR1) is a fitting; the lines under it without a type
(driver, track, connectors) belong with it. The expected unit cost is the
LANDED COST (supplier price in AED + shipping); where the sheet has no landed
cost it is TOTAL COST / qty.
"""
import io
import re

UNITS = re.compile(r"^(pcs?|nos?|no\.?|mtrs?|m|rm|lm|set|sets|lot|ls|ea|each|roll|rolls|kit)$", re.I)
NUM = re.compile(r"^\(?-?(?:AED|USD|EUR)?\s?[\d,]*\.?\d+\)?$")

# heading words -> column key, in the order they appear across the sheet
HEAD = [("SL", "sl"), ("TYPE", "type"), ("BRAND", "brand"), ("IMAGE", "image"), ("DESCRIPTION", "desc"),
        ("UNIT", "unit"), ("QTY", "qty"), ("PRICE", "price"), ("TOTAL", "total"), ("BRAND", "supplier"),
        ("USD", "sup_price"), ("COST", "cost_aed"), ("SHIPPING", "shipping"), ("LANDED", "landed"),
        ("SELLING", "selling"), ("TOTAL", "total_cost"), ("TOTAL", "total_selling"), ("MARGIN", "margin"),
        ("PERCENTAGE", "pct")]
TEXT_COLS = ("sl", "type", "brand", "desc", "supplier")
NUM_COLS = ("qty", "price", "total", "sup_price", "cost_aed", "shipping", "landed", "selling", "total_cost",
            "total_selling", "margin", "pct")


class SheetError(ValueError):
    pass


def num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().replace("AED", "").replace("USD", "").replace("EUR", "").strip()
    if not t or t in ("-", "–"):
        return None
    t = t.replace(",", "")
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    try:
        x = float(t)
    except ValueError:
        return None
    return -x if neg else x


def _fix(t):
    """TRIDONICON/OFF -> TRIDONIC ON/OFF (words run together in the PDF)."""
    t = re.sub(r"([A-Za-z]{4,})(ON/OFF|DALI|0-10V|1-10V)", r"\1 \2", t)
    return re.sub(r"\s+", " ", t).strip()


def split_supplier(text):
    """'Aluds AD13567 - Modern Pg No. 99' -> ('Aluds', 'AD13567 - Modern, Pg No. 99')."""
    text = re.sub(r"\s+", " ", (text or "")).strip(" -")
    if not text or text in ("-",):
        return "", ""
    words = text.split(" ")
    for i, w in enumerate(words):
        if i and (re.search(r"\d", w) or w == "-"):
            ref = " ".join(words[i:]).strip(" -")
            return " ".join(words[:i]).strip(" -"), re.sub(r"\s+(Pg\s*No)", r", \1", ref)
    return text, ""


# ---------- PDF ----------
def _pdf_rows(data):
    import pdfplumber
    rows, totals, title = [], {}, ""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            words = page.extract_words(x_tolerance=1.5, keep_blank_chars=False)
            hdr = [w for w in words if w["text"].upper() == "DESCRIPTION"]
            if not hdr:
                continue
            htop = hdr[0]["top"]
            if not title:
                tl = sorted((w for w in words if w["bottom"] < htop - 4), key=lambda w: (round(w["top"]), w["x0"]))
                title = " ".join(w["text"] for w in tl).strip()
            band = sorted((w for w in words if htop - 14 <= w["top"] <= htop + 14), key=lambda w: w["x0"])
            # column centres from the heading words, in order
            cols, k = [], 0
            for w in band:
                t = w["text"].upper().strip("/")
                if k < len(HEAD) and t.startswith(HEAD[k][0]):
                    cols.append((HEAD[k][1], (w["x0"] + w["x1"]) / 2, w["x0"]))
                    k += 1
            keys = [c[0] for c in cols]
            if "desc" not in keys or "unit" not in keys or "qty" not in keys:
                continue
            centre = {c[0]: c[1] for c in cols}
            left = {c[0]: c[2] for c in cols}
            order = [c[0] for c in cols]

            def col_of(w):
                cx = (w["x0"] + w["x1"]) / 2
                # text columns are left aligned: a word belongs to the last text column it starts after
                if w["x0"] < left.get("unit", 9e9) - 4:
                    best = None
                    for key in ("sl", "type", "brand", "image", "desc"):
                        if key in left and w["x0"] >= left[key] - 6:
                            best = key
                    return best or "sl"
                return min(order, key=lambda key: abs(centre[key] - cx))

            body = [w for w in words if w["top"] > htop + 14]
            for w in body:
                w["col"] = col_of(w)
            anchors = [w for w in body if w["col"] == "unit" and UNITS.match(w["text"])]
            # totals rows: label at the left, figure in the TOTAL column
            for w in body:
                t = w["text"].lower()
                if w["col"] in ("sl", "type") and t in ("gross", "air", "special", "total", "freight", "discount", "sub"):
                    line = sorted((x for x in body if abs(x["top"] - w["top"]) < 3), key=lambda x: x["x0"])
                    label = " ".join(x["text"] for x in line if x["col"] in ("sl", "type", "brand", "image", "desc")).lower()
                    figs = [num(x["text"]) for x in line if x["col"] in ("total", "price", "qty") and num(x["text"]) is not None]
                    if figs and label not in totals:
                        totals[label] = figs[-1]
            if not anchors:
                continue
            anchors.sort(key=lambda w: w["top"])
            stop = min([w["top"] for w in body if w["col"] in ("sl", "type") and w["text"].lower() in ("gross", "total")
                        and w["top"] > anchors[-1]["top"] + 4] or [9e9])
            # numbers: nearest anchor; text: blocks of lines, a block goes to the anchor inside it (else nearest)
            rws = [{"_a": a, "cells": {k: [] for k in TEXT_COLS + NUM_COLS}} for a in anchors]

            def nearest(top):
                return min(range(len(anchors)), key=lambda i: abs(anchors[i]["top"] - top))
            for w in body:
                if w["top"] >= stop - 2:
                    continue
                if w["col"] in NUM_COLS:
                    if NUM.match(w["text"]) or w["text"] in ("-", "–"):
                        rws[nearest(w["top"])]["cells"][w["col"]].append(w)
            for key in TEXT_COLS:
                ws = sorted((w for w in body if w["col"] == key and w["top"] < stop - 2), key=lambda w: (w["top"], w["x0"]))
                lines = []
                for w in ws:
                    if lines and abs(lines[-1][0]["top"] - w["top"]) <= 2.5:
                        lines[-1].append(w)
                    else:
                        lines.append([w])
                blocks = []
                for ln in lines:
                    if blocks and ln[0]["top"] - blocks[-1][-1][0]["bottom"] <= 6:
                        blocks[-1].append(ln)
                    else:
                        blocks.append([ln])
                # a block with no row's figures beside it (a spec split by an empty line)
                # joins the closer of the blocks above and below it
                has = lambda b: any(b[0][0]["top"] - 4 <= x["top"] <= b[-1][0]["bottom"] + 4 for x in anchors)
                i = 0
                while i < len(blocks):
                    b = blocks[i]
                    if not has(b) and len(blocks) > 1:
                        up = b[0][0]["top"] - blocks[i - 1][-1][0]["bottom"] if i > 0 else 9e9
                        dn = blocks[i + 1][0][0]["top"] - b[-1][0]["bottom"] if i + 1 < len(blocks) else 9e9
                        if min(up, dn) < 16:
                            if up <= dn:
                                blocks[i - 1].extend(b)
                            else:
                                blocks[i + 1][:0] = b
                            blocks.pop(i)
                            continue
                    i += 1
                for b in blocks:
                    top, bot = b[0][0]["top"], b[-1][0]["bottom"]
                    inside = [i for i, a in enumerate(anchors) if top - 4 <= a["top"] <= bot + 4]
                    i = inside[0] if len(inside) == 1 else nearest((top + bot) / 2)
                    if len(inside) > 1:  # a block over several rows: each line to its nearest row
                        for ln in b:
                            rws[nearest(ln[0]["top"])]["cells"][key].append(" ".join(x["text"] for x in ln))
                        continue
                    rws[i]["cells"][key].extend(" ".join(x["text"] for x in ln) for ln in b)
            for r in rws:
                c = r["cells"]
                first = lambda k: (num(c[k][0]["text"]) if c[k] else None)
                rows.append({"sl": " ".join(c["sl"]), "type": " ".join(c["type"]).strip(), "brand": " ".join(c["brand"]).strip(),
                             "desc": [_fix(t) for t in c["desc"]], "supplier": " ".join(c["supplier"]),
                             "unit": r["_a"]["text"], **{k: first(k) for k in NUM_COLS}})
    return title, rows, totals


# ---------- Excel ----------
def _xlsx_pictures(data, sheet):
    """(row, picture bytes) for each picture on the sheet (row counted from 0, as the grid)."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data))
        ws = wb[sheet]
    except Exception:
        return []
    out = []
    for im in getattr(ws, "_images", []):
        fr = getattr(im.anchor, "_from", None)
        try:
            raw = im._data()
        except Exception:
            continue
        if fr is not None and raw and len(raw) > 4000:  # skip tiny icons and blanks
            out.append((fr.row, raw))
    return out


def _xlsx_rows(data):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception:
        raise SheetError("That Excel file can't be opened")
    meta = {}
    for ws in wb.worksheets:  # the quotation's cover sheet: number, date, client, project
        for r in ws.iter_rows(max_row=40, values_only=True):
            cells = [c for c in r if c not in (None, "")]
            for j, c in enumerate(cells):
                t = re.sub(r"^[•\-\s]+", "", str(c)).strip()
                m = re.match(r"^(quotation no|quote no|date|to|project|subject|currency|scope|delivery time|delivery|validity|payment terms|payment)\s*:?\s*$", t, re.I)
                if m and j + 1 < len(cells):
                    v = cells[j + 1]
                    meta.setdefault(m.group(1).lower(), v.strip().lstrip(":").strip() if isinstance(v, str) else v)
                m = re.match(r"^(to|project)\s+:\s*(.+)$", t, re.I | re.S)
                if m:
                    meta.setdefault(m.group(1).lower(), m.group(2))
                m = re.match(r"^dear\s+([^,\n]+)", t, re.I)
                if m:
                    meta.setdefault("contact", m.group(1).strip())
    for ws in wb.worksheets:
        grid = [list(r) for r in ws.iter_rows(values_only=True)]
        for hi, r in enumerate(grid[:30]):
            names = [re.sub(r"\s+", " ", str(c or "")).strip().upper() for c in r]
            if "DESCRIPTION" in names and any(n == "UNIT" for n in names):
                break
        else:
            continue
        title = " ".join(str(c) for r in grid[:hi] for c in r if c).strip()
        cols, k = {}, 0
        for j, n in enumerate(names):
            if not n:
                continue
            while k < len(HEAD) and not n.startswith(HEAD[k][0]) and not (HEAD[k][1] == "qty" and "QTY" in n):
                k += 1
            if k < len(HEAD):
                cols[HEAD[k][1]] = j
                k += 1
        if "qty" not in cols:
            cols["qty"] = next((j for j, n in enumerate(names) if "QTY" in n), None)
        rows, totals = [], {}
        g = lambda r, key: r[cols[key]] if key in cols and cols[key] is not None and cols[key] < len(r) else None
        pics = _xlsx_pictures(data, ws.title)
        for gi, r in enumerate(grid[hi + 1:], start=hi + 1):
            unit = str(g(r, "unit") or "").strip()
            lab = " ".join(str(c) for c in r[:max(1, cols.get("desc", 1))] if c).lower()
            if not unit and re.search(r"gross|freight|discount|total", lab):
                fig = num(g(r, "total"))
                if fig is None:
                    fig = next((num(c) for c in r if num(c) is not None), None)
                if fig is not None:
                    totals[lab] = fig
                continue
            if not UNITS.match(unit):
                continue
            desc = [_fix(t) for t in str(g(r, "desc") or "").split("\n") if t.strip()]
            label = str(g(r, "brand") or "").strip()
            img = str(g(r, "image") or "").strip()
            if not label and img and not img.startswith("#"):
                label = img  # 'DRIVER' typed in the image column
            rows.append({"_gi": gi, "sl": str(g(r, "sl") or ""), "type": str(g(r, "type") or "").strip(),
                         "brand": label, "desc": desc,
                         "supplier": str(g(r, "supplier") or "").replace("\n", " "), "unit": unit,
                         **{key: num(g(r, key)) for key in NUM_COLS}})
        # a picture belongs to the line whose row it starts on (or the rows down to the next line)
        starts = [r["_gi"] for r in rows]
        for i, r in enumerate(rows):
            end = starts[i + 1] if i + 1 < len(starts) else 10 ** 9
            mine = [p for p in pics if r["_gi"] <= p[0] < end]
            r["image"] = max(mine, key=lambda p: len(p[1]))[1] if mine else None
        if meta.get("project"):
            title = str(meta["project"]).strip(" :")
        return title, rows, totals, meta
    raise SheetError("No sheet with DESCRIPTION and UNIT headings found")


def read(data, filename=""):
    meta = {}
    if data[:4] == b"%PDF" or data.lstrip()[:5] == b"%PDF-":
        title, rows, totals = _pdf_rows(data)
    elif data[:2] == b"PK":
        title, rows, totals, meta = _xlsx_rows(data)
    else:
        raise SheetError("Upload the costing sheet as PDF or Excel (.xlsx)")
    if not rows:
        raise SheetError("No item lines found. Is this a costing sheet (SL NO / TYPE / DESCRIPTION / UNIT / TOTAL QTY …)?")
    lines, parent = [], None
    for r in rows:
        qty = r["qty"] or 0
        if qty <= 0:
            continue
        main = bool(r["type"] and re.match(r"^[A-Z]{1,4}\d", r["type"]))
        landed = r["total_cost"] / qty if r["total_cost"] and qty else r["landed"]
        sup, ref = split_supplier(r["supplier"])
        cur = None
        if r["sup_price"] and r["cost_aed"]:
            cur = "EUR" if r["cost_aed"] / r["sup_price"] > 4.15 else "USD"
        if main:
            parent = r["type"]
            desc = "\n".join(r["desc"])
            label = next((re.sub(r"^model\s*:\s*", "", t, flags=re.I) for t in r["desc"] if t.lower().startswith("model")), "")
        else:
            d = " ".join(r["desc"])
            lab = r["brand"].strip()
            if lab and lab.lower() not in d.lower() and not set(lab.lower().split()) <= set(d.lower().split()):
                d = f"{d} ({lab.title()})" if d else lab.title()
            desc, label = d, d
        price = r["price"] or 0.0
        if not price and r["total"] and qty:
            price = r["total"] / qty
        lines.append({"type_code": r["type"] if main else "", "group": parent or "", "brand": r["brand"] if main else "",
                      "label": label or (r["desc"][0] if r["desc"] else ""), "description": desc,
                      "unit": "m" if re.match(r"^(m|mtrs?|rm|lm)$", r["unit"], re.I) else "pcs", "qty": int(round(qty)),
                      "qty_text": qty, "unit_price": round(price, 2), "unit_cost": round(landed or 0.0, 4),
                      "supplier": sup, "supplier_ref": ref, "supplier_price": r["sup_price"], "supplier_currency": cur,
                      "to_confirm": any("to be confirmed" in t.lower() for t in r["desc"]), "image": r.get("image"),
                      "_raw": {"sl": "1" if main else "", "_desc": [t for t in r["desc"] if "to be confirmed" not in t.lower()],
                               "_brandcol": r["brand"], "_lead": (r["desc"][0] if r["desc"] else r["brand"])}})
    def tot(*keys):
        for lab, v in totals.items():
            if all(k in lab for k in keys):
                return v
        return None
    gross = tot("gross")
    freight = tot("freight") or tot("customs") or 0.0
    discount = abs(tot("discount") or 0.0)
    grand = next((v for lab, v in totals.items() if lab.startswith("total amount") or lab == "total"), None)
    qno = str(meta.get("quotation no") or meta.get("quote no") or "").strip() or None
    qdate = meta.get("date")
    if qdate is not None and not hasattr(qdate, "year"):
        m = re.match(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", str(qdate))
        if m:
            from datetime import datetime
            y = int(m.group(3)); y = y + 2000 if y < 100 else y
            try:
                qdate = datetime(y, int(m.group(2)), int(m.group(1)))
            except ValueError:
                qdate = None
        else:
            qdate = None
    client = re.sub(r"\s+", " ", str(meta.get("to") or "").strip(" :\n").split("\n")[0]).strip(" :")
    clean = lambda v: re.sub(r"\s+", " ", str(v)).strip(" :") if v not in (None, "") else None
    terms = {"scope": clean(meta.get("scope")), "delivery_time": clean(meta.get("delivery time") or meta.get("delivery")),
             "payment_terms": clean(meta.get("payment terms") or meta.get("payment")), "validity": clean(meta.get("validity"))}
    return {"title": re.sub(r"\s+", " ", title).strip(" _-"), "lines": lines, "gross": gross, "freight": freight,
            "discount": discount, "total": grand, "quote_number": qno, "quote_date": qdate,
            "client": client[:120] or None, "contact": meta.get("contact"), "terms": terms}


# ---------- into the app ----------
def _words(t):
    return set(re.findall(r"[a-z0-9]+", (t or "").lower())) - {"retail", "lighting", "the", "and", "costing", "sheet", "r1", "r2", "r3", "r4", "rev"}


def suggest_project(db, sheet, filename=""):
    """The project whose name best matches the sheet's title or file name."""
    from app import models
    want = _words(sheet.get("title")) | _words(re.sub(r"\d{1,2}\.\d{1,2}\.\d{2,4}", "", filename or ""))
    best, score = None, 0.0
    for p in db.query(models.Project).all():
        have = _words(p.name)
        if not have:
            continue
        sc = len(have & want) / len(have)
        if sc > score:
            best, score = p, sc
    return best if score >= 0.6 else None


def _spec(line):
    """The quotation description: the spec, with the brand after the model line."""
    d = line["description"]
    if line.get("brand") and "brand" not in d.lower():
        out, done = [], False
        for t in d.split("\n"):
            out.append(t)
            if not done and t.lower().startswith("model"):
                out.append(f"Brand: {line['brand']}")
                done = True
        if not done:
            out.insert(0, f"Brand: {line['brand']}")
        d = "\n".join(out)
    return d


def _category_fix(d, ln):
    """Where the general guess finds nothing (or the wrong thing): from the spec's Type line and the unit."""
    name = (d.get("name") or "").lower()
    spec = (d.get("spec") or "").lower()
    if "profile" in name:
        return "Accessories"
    if "driver" in name:
        return "Drivers"
    if re.search(r"connector|end\s?cap|live end|feeder|track channel|suspension", name) and ln.get("group"):
        return "Track Accessories"
    if d.get("category"):
        return d["category"]
    typ = re.search(r"type\s*:\s*([^\n]+)", spec)
    typ = typ.group(1) if typ else ""
    if ln["unit"] == "m" or re.search(r"w\s*/\s*m|strip|\bline\b", name + " " + typ):
        return "Strip Light"
    if "track" in typ:
        return "48V Track Light" if "48v" in spec else "230V Track Light"
    if "semi" in typ and "recess" in typ:
        return "Semi Recessed Light"
    if "recess" in typ or "downlight" in typ:
        return "Downlight"
    if "spot" in typ:
        return "Spotlight"
    if "surface" in typ or "wall" in typ or "panel" in name or "pendant" in typ:
        return "Surface Mounted"
    return None


def _save_picture(raw):
    import types
    from app.utils import save_product_image
    try:
        return save_product_image(types.SimpleNamespace(content_type="image/png", file=io.BytesIO(raw)))
    except Exception:
        return None


def _products(db, sheet, user, save=False):
    """The product each line stands for: found in the product list (same item
    seen before) or made new from the sheet, the same way a quotation PDF import
    makes them. Returns [(product, is_new)] in line order."""
    from app import models
    from app.naming import standard_name, standard_sku
    from app.pdf_import import product_defs
    from app.utils import log_activity
    items = [dict(ln["_raw"]) for ln in sheet["lines"]]
    product_defs(items, "lighting")
    out, by_key = [], {}
    for ln, it in zip(sheet["lines"], items):
        d = it["_product"]
        key = d["key"][:500]
        if key in by_key:
            out.append((by_key[key], False))
            continue
        prod = db.query(models.Product).filter(models.Product.match_key == key).first()
        new = prod is None
        if new:
            d["category"] = _category_fix(d, ln)
            name = standard_name(d["name"], d["brand"], d["category"])
            base = standard_sku(d["name"], d["brand"], d["category"]) or d["sku"] or "ITEM"
            sku, n = base, 2
            while db.query(models.Product).filter(models.Product.sku == sku).first():
                sku, n = f"{base[:60]}-{n}", n + 1
            prod = models.Product(
                sku=sku, name=name, brand=d["brand"], category=d["category"], product_type=d["product_type"],
                supplier=ln["supplier"] or None, factory_ref=(ln.get("supplier_ref") or None), unit="m" if ln["unit"] == "m" else "pcs",
                cost_currency="AED", cost_amount=round(ln["unit_cost"], 4), landed_pct=0.0, cost_price=round(ln["unit_cost"], 4),
                selling_price=ln["unit_price"], reorder_level=0, is_active=True, spec_summary=d["spec"], match_key=key)
            if save and ln.get("image"):
                prod.image_path = _save_picture(ln["image"])
            db.add(prod)
            db.flush()
            log_activity(db, user, "product", prod.id, f"{prod.sku} — {prod.name}", "created", "from costing sheet")
        else:
            if not prod.is_active:
                prod.is_active = True
            if not prod.supplier and ln["supplier"]:
                prod.supplier = ln["supplier"]
            if not prod.factory_ref and ln.get("supplier_ref"):
                prod.factory_ref = ln["supplier_ref"]  # the factory's name / model, for our reference
            if save and not prod.image_path and ln.get("image"):
                prod.image_path = _save_picture(ln["image"])
            if not prod.cost_price and ln["unit_cost"]:
                prod.cost_currency, prod.cost_amount, prod.landed_pct, prod.cost_price = "AED", ln["unit_cost"], 0.0, ln["unit_cost"]
        by_key[key] = prod
        out.append((prod, new))
    return out


def _terms(q, sheet):
    """The cover page from the sheet: contact, scope, delivery, payment, validity."""
    from datetime import datetime, timedelta
    t = sheet.get("terms") or {}
    if sheet.get("contact"):
        q.attention_to = str(sheet["contact"])[:255]
    for k in ("scope", "delivery_time", "payment_terms"):
        if t.get(k):
            setattr(q, k, t[k][:255])
    v = (t.get("validity") or "").lower()
    m = re.search(r"(\d+)\s*(day|week|month)", v)
    if m:
        n = int(m.group(1)) * {"day": 1, "week": 7, "month": 30}[m.group(2)]
        q.valid_until = (q.created_at or datetime.utcnow()) + timedelta(days=n)


def apply(db, project, sheet, user, save=False):
    """Put the sheet on the project's quotation: a new quotation if it has none,
    otherwise the expected cost and supplier of each matching line. Returns
    what it did, line by line, and the expected figures after."""
    from app import models, workflow
    from app.routers.quotations import _next_quote_number
    from app.utils import log_activity
    q = workflow.governing_quotation(project)
    rows, notes = [], []
    if q is None:
        stage = project.status.value if project.status else "enquiry"
        status = models.DocStatus.accepted if stage in ("approved", "ordered", "delivered", "installed", "commissioned", "closed") \
            else models.DocStatus.sent
        number = sheet.get("quote_number")
        if not number or db.query(models.Quotation).filter(models.Quotation.quote_number == number).first():
            number = _next_quote_number(db)
        q = models.Quotation(quote_number=number, customer_id=project.customer_id, project_id=project.id,
                             status=status, division=project.division, category=project.category, currency="AED",
                             subject=project.name, freight_charges=sheet["freight"] or 0.0, transportation_charges="0",
                             vat_percent=5.0)
        prods = _products(db, sheet, user, save)
        for ln, (prod, is_new) in zip(sheet["lines"], prods):
            ln["_prod"] = (prod, is_new)
            q.items.append(models.QuotationItem(
                product_id=prod.id, product=prod,
                type_code=ln["type_code"] or None, description=_spec(ln), quantity=ln["qty"], unit_price=ln["unit_price"],
                unit_cost=ln["unit_cost"], discount_pct=0.0, unit="m" if ln["unit"] == "m" else None,
                supplier=ln["supplier"] or None, supplier_ref=ln["supplier_ref"] or None,
                supplier_price=ln["supplier_price"], supplier_currency=ln["supplier_currency"]))
            rows.append({"action": "add", "line": ln})
        disc = sheet["discount"] or 0.0
        if disc and q.items:  # the special discount, spread over every line so the total comes out exact
            gross = sum(i.quantity * i.unit_price for i in q.items)
            for i in q.items:
                i.discount_pct = disc / gross * 100
            diff = round(gross - disc, 2) - round(sum(i.line_total for i in q.items), 2)
            if abs(diff) >= 0.005:
                big = max(q.items, key=lambda i: i.quantity * i.unit_price)
                big.discount_pct -= diff / (big.quantity * big.unit_price) * 100
        if sheet.get("quote_date"):
            q.created_at = sheet["quote_date"]
        _terms(q, sheet)
        db.add(q)
        db.flush()
        workflow.on_quotation_saved(db, q, user, created=True)
        log_activity(db, user, "quotation", q.id, q.quote_number, "created", "from costing sheet")
        mode = "new"
    else:
        mode = "update"
        items = list(q.items)
        groups, cur = {}, ""
        for i in items:
            if i.type_code:
                cur = i.type_code.strip().upper()
            groups.setdefault(cur, []).append(i)
        used = set()
        prods = _products(db, sheet, user, save)
        for ln, pr in zip(sheet["lines"], prods):
            ln["_prod"] = pr
            g = (ln["type_code"] or ln["group"] or "").strip().upper()
            cands = [i for i in groups.get(g, []) if i.id not in used]
            hit = None
            if ln["type_code"]:
                hit = next((i for i in cands if (i.type_code or "").strip().upper() == g), None)
            else:
                want = _words(ln["description"])
                best, score = None, 0.0
                for i in cands:
                    if i.type_code:
                        continue
                    have = _words(i.description or (i.product.name if i.product else ""))
                    sc = len(want & have) / max(1, min(len(want), len(have)))
                    if sc > score:
                        best, score = i, sc
                hit = best if score >= 0.5 else None
            if not hit:
                rows.append({"action": "missing", "line": ln})
                continue
            used.add(hit.id)
            if not hit.product_id:
                hit.product_id, hit.product = ln["_prod"][0].id, ln["_prod"][0]
            diffs = []
            if hit.quantity != ln["qty"]:
                diffs.append(f"qty {hit.quantity} in the app")
            if abs((hit.unit_price or 0) - ln["unit_price"]) > 0.005:
                diffs.append(f"price {hit.unit_price:,.2f} in the app")
            old = hit.unit_cost or 0.0
            hit.unit_cost = ln["unit_cost"]
            if ln["supplier"] or ln["supplier_price"]:
                hit.supplier, hit.supplier_ref = ln["supplier"] or hit.supplier, ln["supplier_ref"] or hit.supplier_ref
                hit.supplier_price, hit.supplier_currency = ln["supplier_price"], ln["supplier_currency"]
            rows.append({"action": "cost", "line": ln, "old_cost": old, "diffs": diffs})
        if any(r["action"] == "missing" for r in rows):
            notes.append("Lines marked 'Not on the quotation' are not added: add them to the quotation by hand if they belong.")
        if abs((q.freight_charges or 0) - (sheet["freight"] or 0)) > 0.005:
            notes.append(f"Freight on the sheet {sheet['freight'] or 0:,.2f}; on the quotation {q.freight_charges or 0:,.2f} (not changed).")
        log_activity(db, user, "quotation", q.id, q.quote_number, "updated", "expected costs from costing sheet")
    db.flush()
    db.refresh(q)
    sheet_total = sheet.get("total")
    if sheet_total is not None and abs(q.grand_total - sheet_total) > 0.5:
        notes.append(f"The quotation's total is {q.grand_total:,.2f}; the sheet's is {sheet_total:,.2f}.")
    if sheet.get("client") and project.customer and sheet["client"].lower()[:12] not in \
            f"{project.customer.company or ''} {project.customer.name or ''}".lower():
        notes.append(f"The sheet is addressed to {sheet['client']}; the project's client is "
                     f"{project.customer.company or project.customer.name} (not changed).")
    if mode == "new":
        t = sheet.get("terms") or {}
        got = [x for x, k in (("contact", sheet.get("contact")), ("scope", t.get("scope")), ("delivery", t.get("delivery_time")),
                               ("payment", t.get("payment_terms")), ("validity", t.get("validity"))) if k]
        if got:
            notes.append("From the sheet's cover page: " + ", ".join(got) + ".")
    photos = sum(1 for ln in sheet["lines"] if ln.get("image"))
    if photos:
        notes.append(f"{photos} product photo{'s' if photos != 1 else ''} taken from the sheet (for products that have none yet).")
    if any(ln["to_confirm"] for ln in sheet["lines"]):
        notes.append("Some quantities are marked 'to be confirmed' on the sheet.")
    made = {p.id: p for ln in sheet["lines"] if ln.get("_prod") and ln["_prod"][1] for p in [ln["_prod"][0]]}
    if made:
        notes.insert(0, f"{len(made)} new product{'s' if len(made) != 1 else ''} will be added to Products (shown 'New'); "
                        "items already in Products are reused.")
    return {"mode": mode, "new_products": len(made), "quotation": {"id": q.id, "number": q.quote_number, "status": q.status.value,
                                        "items": q.gross_total, "freight": q.freight_charges or 0.0, "total": q.grand_total,
                                        "cost": q.total_cost},
            "rows": [{"action": r["action"], "type_code": r["line"]["type_code"], "label": r["line"]["label"],
                      "qty": r["line"]["qty"], "unit": r["line"]["unit"], "unit_price": r["line"]["unit_price"],
                      "unit_cost": r["line"]["unit_cost"], "supplier": " ".join(x for x in (r["line"]["supplier"], r["line"]["supplier_ref"]) if x),
                      "supplier_price": r["line"]["supplier_price"], "supplier_currency": r["line"]["supplier_currency"],
                      "old_cost": r.get("old_cost"), "diffs": r.get("diffs", []), "to_confirm": r["line"]["to_confirm"],
                      "photo": bool(r["line"].get("image")),
                      "product": ({"sku": r["line"]["_prod"][0].sku, "name": r["line"]["_prod"][0].name,
                                   "category": r["line"]["_prod"][0].category, "new": r["line"]["_prod"][1]}
                                  if r["line"].get("_prod") else None)}
                     for r in rows],
            "notes": notes}
