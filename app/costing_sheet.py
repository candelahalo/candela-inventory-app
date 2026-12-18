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
def _xlsx_rows(data):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception:
        raise SheetError("That Excel file can't be opened")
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
        for r in grid[hi + 1:]:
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
            rows.append({"sl": str(g(r, "sl") or ""), "type": str(g(r, "type") or "").strip(),
                         "brand": str(g(r, "brand") or "").strip(), "desc": desc,
                         "supplier": str(g(r, "supplier") or "").replace("\n", " "), "unit": unit,
                         **{key: num(g(r, key)) for key in NUM_COLS}})
        return title, rows, totals
    raise SheetError("No sheet with DESCRIPTION and UNIT headings found")


def read(data, filename=""):
    if data[:4] == b"%PDF" or data.lstrip()[:5] == b"%PDF-":
        title, rows, totals = _pdf_rows(data)
    elif data[:2] == b"PK":
        title, rows, totals = _xlsx_rows(data)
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
                      "to_confirm": any("to be confirmed" in t.lower() for t in r["desc"])})
    def tot(*keys):
        for lab, v in totals.items():
            if all(k in lab for k in keys):
                return v
        return None
    gross = tot("gross")
    freight = tot("freight") or tot("customs") or 0.0
    discount = abs(tot("discount") or 0.0)
    grand = next((v for lab, v in totals.items() if lab.startswith("total amount") or lab == "total"), None)
    return {"title": re.sub(r"\s+", " ", title).strip(" _-"), "lines": lines, "gross": gross, "freight": freight,
            "discount": discount, "total": grand}
