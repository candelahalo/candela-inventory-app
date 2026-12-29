from fastapi import APIRouter, Request, Depends, HTTPException
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app import models

router = APIRouter(tags=["UI"])
templates = Jinja2Templates(directory="app/templates")
from app import categories as _categories  # noqa: E402
templates.env.globals["category_config"] = _categories.config  # the current list, for app.js


@router.get("/")
def ui_dashboard(request: Request):
    return templates.TemplateResponse("dashboard.html", {"request": request, "active": "dashboard"})


@router.get("/products")
def ui_products(request: Request):
    return templates.TemplateResponse("products.html", {"request": request, "active": "products"})


@router.get("/products/view/{product_id}")
def ui_product_detail(product_id: int, request: Request, db: Session = Depends(get_db)):
    product = db.query(models.Product).get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return templates.TemplateResponse(
        "product_detail.html",
        {"request": request, "active": "products", "product_id": product_id},
    )


@router.get("/customers/view/{customer_id}")
def ui_customer_detail(customer_id: int, request: Request, db: Session = Depends(get_db)):
    if not db.query(models.Customer).get(customer_id):
        raise HTTPException(status_code=404, detail="Customer not found")
    return templates.TemplateResponse(
        "customer_detail.html",
        {"request": request, "active": "customers", "customer_id": customer_id},
    )


@router.get("/orders")
def ui_orders(request: Request):
    return templates.TemplateResponse("orders.html", {"request": request, "active": "orders"})


@router.get("/shipments")
def ui_shipments(request: Request):
    return templates.TemplateResponse("shipments.html", {"request": request, "active": "shipments"})


@router.get("/costing")
def ui_costing(request: Request):
    return templates.TemplateResponse("costing.html", {"request": request, "active": "costing"})


@router.get("/costing-sheet/{quotation_id}")
def ui_quote_costing(quotation_id: int, request: Request, db: Session = Depends(get_db)):
    if not db.get(models.Quotation, quotation_id):
        raise HTTPException(status_code=404, detail="Quotation not found")
    return templates.TemplateResponse("quote_costing.html", {"request": request, "active": "costing", "quotation_id": quotation_id})


@router.get("/stock")
def ui_stock(request: Request):
    return templates.TemplateResponse("stock.html", {"request": request, "active": "stock"})


@router.get("/customers")
def ui_customers(request: Request):
    return templates.TemplateResponse("customers.html", {"request": request, "active": "customers"})


@router.get("/datasheets")
def ui_datasheets(request: Request):
    return templates.TemplateResponse("datasheets.html", {"request": request, "active": "datasheets"})


@router.get("/login")
def ui_login(request: Request):
    return templates.TemplateResponse("login.html", {"request": request, "active": "login"})


@router.get("/settings")
def ui_settings(request: Request):
    return templates.TemplateResponse("settings.html", {"request": request, "active": "settings"})


@router.get("/import")
def ui_import(request: Request):
    return templates.TemplateResponse("import.html", {"request": request, "active": "settings"})


@router.get("/suppliers")
def ui_suppliers(request: Request):
    return templates.TemplateResponse("suppliers.html", {"request": request, "active": "suppliers"})


@router.get("/suppliers/view/{supplier_id}")
def ui_supplier_view(supplier_id: int, request: Request):
    return templates.TemplateResponse("supplier_detail.html", {"request": request, "active": "suppliers", "supplier_id": supplier_id})


@router.get("/documents")
def ui_documents(request: Request):
    return templates.TemplateResponse("documents.html", {"request": request, "active": "documents"})


@router.get("/activity")
def ui_activity(request: Request):
    return templates.TemplateResponse("activity.html", {"request": request, "active": "activity"})


@router.get("/quotations")
def ui_quotations(request: Request):
    return templates.TemplateResponse("quotations.html", {"request": request, "active": "quotations"})


@router.get("/projects")
def ui_projects(request: Request):
    return templates.TemplateResponse("projects.html", {"request": request, "active": "projects"})


@router.get("/projects/view/{project_id}")
def ui_project_detail(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = db.query(models.Project).get(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return templates.TemplateResponse(
        "project_detail.html",
        {"request": request, "active": "projects", "project_id": project_id},
    )
