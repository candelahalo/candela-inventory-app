"""Merging products that are the same item (e.g. ZENO L 35W entered once per CCT):
one is kept, everything that used the others moves to it, the others go.

  - quotation lines, supplier-order lines and datasheets point to the kept product
  - stock movements move too (their reference says which product they came from),
    so the stock of both adds up on the kept one
  - the kept product takes over a photo, supplier, factory model or retail /
    residential setting it doesn't have yet
"""
from app import models
from app.utils import log_activity


def usage(db, pid):
    return (db.query(models.QuotationItem).filter(models.QuotationItem.product_id == pid).count()
            + db.query(models.PurchaseOrderItem).filter(models.PurchaseOrderItem.product_id == pid).count()
            + db.query(models.StockMovement).filter(models.StockMovement.product_id == pid).count())


def merge(db, keep, others, username):
    """Moves everything from others onto keep and deletes others. The caller commits."""
    for o in others:
        if o.id == keep.id:
            continue
        for line in db.query(models.QuotationItem).filter(models.QuotationItem.product_id == o.id):
            line.product_id = keep.id
        for line in db.query(models.PurchaseOrderItem).filter(models.PurchaseOrderItem.product_id == o.id):
            line.product_id = keep.id
        for line in db.query(models.PurchaseOrderItem).filter(models.PurchaseOrderItem.kit_id == o.id):
            line.kit_id = keep.id
        for m in db.query(models.StockMovement).filter(models.StockMovement.product_id == o.id):
            m.product_id = keep.id
            m.reference = ((m.reference or "") + f" (was {o.sku})").strip()[:255]
        for d in db.query(models.Datasheet).filter(models.Datasheet.product_id == o.id):
            d.product_id = keep.id
        for pp in db.query(models.ProductPart).filter(models.ProductPart.part_id == o.id):
            pp.part_id = keep.id
        for pp in db.query(models.ProductPart).filter(models.ProductPart.kit_id == o.id):
            if db.query(models.ProductPart).filter(models.ProductPart.kit_id == keep.id).count():
                db.delete(pp)  # the kept one has its own part list
            else:
                pp.kit_id = keep.id
        for f in ("image_path", "supplier", "factory_ref", "spec_summary", "series", "variant", "options"):
            if not getattr(keep, f) and getattr(o, f):
                setattr(keep, f, getattr(o, f))
        if o.segment and keep.segment != o.segment:
            keep.segment = o.segment if not keep.segment else "both"
        log_activity(db, username, "product", keep.id, f"{keep.sku} — {keep.name}", "merged",
                     f"{o.sku} — {o.name} merged into it")
        db.flush()
        db.delete(o)
    db.flush()
