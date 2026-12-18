"""Project costing: expected against actual cost and profit. Admins only."""
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app import auth, costing, costing_sheet, fx, models
from app.database import get_db

router = APIRouter(prefix="/costing", tags=["Project costing"], dependencies=[Depends(auth.require_admin)])


@router.get("/")
def all_projects(db: Session = Depends(get_db)):
    """Every project with a supplier order, an accepted quotation, or a
    quotation with expected costs (e.g. from a costing sheet)."""
    rates, shipments, out = fx.rates(db), {}, []
    ordered = {pid for (pid,) in db.query(models.PurchaseOrder.project_id).distinct().all() if pid}
    for p in db.query(models.Project).order_by(models.Project.id.desc()).all():
        if p.id not in ordered and not any(q.status == models.DocStatus.accepted or any(i.unit_cost for i in q.items)
                                           for q in p.quotations):
            continue
        c = costing.project_costing(db, p, rates, shipments)
        out.append({k: v for k, v in c.items() if k not in ("lines", "orders")})
    return out


def _sheet(file):
    data = file.file.read(25 * 1024 * 1024 + 1)
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="That file is over 25 MB")
    try:
        return costing_sheet.read(data, file.filename or "")
    except costing_sheet.SheetError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        raise HTTPException(status_code=400, detail="That costing sheet couldn't be read. Send it to be checked.")


def _new_project(db, name, client, category, user):
    """A new project (and client, if new) for a costing sheet with no project in the app."""
    from app import workflow
    from app.utils import log_activity
    name, client = (name or "").strip()[:255], (client or "").strip()[:255]
    if not name:
        raise HTTPException(status_code=400, detail="Give the new project a name")
    if not client:
        raise HTTPException(status_code=400, detail="Give the new project's client")
    cu = db.query(models.Customer).filter(models.Customer.company.ilike(client)).first() \
        or db.query(models.Customer).filter(models.Customer.name.ilike(client)).first()
    if not cu:
        cu = models.Customer(name=client, company=client, category=category or "retail")
        db.add(cu)
        db.flush()
        log_activity(db, user, "customer", cu.id, cu.name, "created", "from costing sheet")
    st = models.ProjectStatus.enquiry
    pr = models.Project(project_number=workflow.next_project_number(db), name=name, customer_id=cu.id,
                        division="lighting", category=category or "retail", status=st)
    db.add(pr)
    db.flush()
    pr.status_history.append(models.ProjectStatusHistory(status=st, notes="Project created from a costing sheet"))
    log_activity(db, user, "project", pr.id, f"{pr.project_number} — {pr.name}", "created", "from costing sheet")
    return pr, cu


def _sheet_run(file, project_id, db, current, save, new_name=None, new_client=None, new_category=None):
    sheet = _sheet(file)
    made = None
    if new_name:
        project, cu = _new_project(db, new_name, new_client, new_category, current.username)
        made = {"customer": cu.company or cu.name}
    else:
        project = db.get(models.Project, project_id) if project_id else costing_sheet.suggest_project(db, sheet, file.filename or "")
    out = {"title": sheet["title"], "file": file.filename, "lines": len(sheet["lines"]),
           "sheet": {"items": sheet["gross"], "freight": sheet["freight"], "discount": sheet["discount"], "total": sheet["total"],
                     "cost": round(sum(l["qty"] * l["unit_cost"] for l in sheet["lines"]), 2)},
           "project": None, "saved": False,
           "guess": {"name": sheet["title"], "client": sheet.get("client") or ""}}
    if not project:
        out["need_project"] = True
        return out
    out["project"] = {"id": project.id, "number": project.project_number, "name": project.name,
                      "suggested": not project_id and not made, "new": made}
    try:
        out.update(costing_sheet.apply(db, project, sheet, current.username, save))
        db.flush()
        db.refresh(project)
        c = costing.project_costing(db, project)
        out["costing"] = {k: c[k] for k in ("net", "expected_cost", "expected_profit", "expected_pct")}
    except HTTPException:
        db.rollback()
        raise
    if save:
        db.commit()
        out["saved"] = True
    else:
        db.rollback()
    return out


@router.post("/sheet/preview")
def sheet_preview(file: UploadFile = File(...), project_id: Optional[int] = Form(None),
                  new_project: Optional[str] = Form(None), new_client: Optional[str] = Form(None),
                  new_category: Optional[str] = Form(None), db: Session = Depends(get_db),
                  current: models.User = Depends(auth.require_admin)):
    """Read a costing sheet and show what it would do (nothing saved). With new_project, a new
    project (and client) is made for it."""
    return _sheet_run(file, project_id, db, current, False, new_project, new_client, new_category)


@router.post("/sheet/save")
def sheet_save(file: UploadFile = File(...), project_id: Optional[int] = Form(None),
               new_project: Optional[str] = Form(None), new_client: Optional[str] = Form(None),
               new_category: Optional[str] = Form(None), db: Session = Depends(get_db),
               current: models.User = Depends(auth.require_admin)):
    if not project_id and not new_project:
        raise HTTPException(status_code=400, detail="Choose the project, or make a new one")
    return _sheet_run(file, project_id, db, current, True, new_project, new_client, new_category)


@router.get("/{project_id}")
def one_project(project_id: int, db: Session = Depends(get_db)):
    project = db.get(models.Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return costing.project_costing(db, project)
