"""Project costing: expected against actual cost and profit. Admins only."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import auth, costing, fx, models
from app.database import get_db

router = APIRouter(prefix="/costing", tags=["Project costing"], dependencies=[Depends(auth.require_admin)])


@router.get("/")
def all_projects(db: Session = Depends(get_db)):
    """Every project with a supplier order or an accepted quotation."""
    rates, shipments, out = fx.rates(db), {}, []
    ordered = {pid for (pid,) in db.query(models.PurchaseOrder.project_id).distinct().all() if pid}
    for p in db.query(models.Project).order_by(models.Project.id.desc()).all():
        if p.id not in ordered and not any(q.status == models.DocStatus.accepted for q in p.quotations):
            continue
        c = costing.project_costing(db, p, rates, shipments)
        out.append({k: v for k, v in c.items() if k not in ("lines", "orders")})
    return out


@router.get("/{project_id}")
def one_project(project_id: int, db: Session = Depends(get_db)):
    project = db.get(models.Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return costing.project_costing(db, project)
