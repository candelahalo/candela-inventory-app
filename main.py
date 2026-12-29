from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.routers import (products, stock, customers, quotations, projects,
                         datasheets, activity, auth_router, backup,
                         reports_router, ui, orders, rates, documents, shipments, costing, importer, quote_costing, suppliers,
                         categories_router)

app = FastAPI(title="Candela Inventory, Stock & Project Tracker", version="0.4.0")

# CORS - tighten allow_origins to your actual frontend domain(s) before production use
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="app/static"), name="static")


@app.middleware("http")
async def current_categories(request, call_next):
    """Product categories are edited in Settings: keep this process's copy current."""
    from app import categories
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        categories.refresh(db)
    except Exception:  # noqa: BLE001 - keep serving with the last list
        pass
    finally:
        db.close()
    return await call_next(request)


@app.middleware("http")
async def no_cache_html(request, call_next):
    """Stop browsers caching page HTML.

    Static files are versioned with ?v=N, but the pages themselves aren't -
    so a cached page could keep running old inline JavaScript against a
    newer API, which is exactly how the PDF download kept failing after
    the endpoints changed.
    """
    response = await call_next(request)
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers["Cache-Control"] = "no-store, must-revalidate"
    return response

# JSON API routers
app.include_router(products.router)
app.include_router(stock.router)
app.include_router(customers.router)
app.include_router(quotations.download_router)
app.include_router(quotations.router)
app.include_router(projects.router)
app.include_router(orders.router)
app.include_router(orders.download_router)
app.include_router(documents.router)
app.include_router(shipments.router)
app.include_router(costing.router)
app.include_router(quote_costing.router)
app.include_router(suppliers.router)
app.include_router(categories_router.router)
app.include_router(importer.router)
app.include_router(rates.router)
app.include_router(datasheets.public_router)
app.include_router(datasheets.router)
app.include_router(activity.router)
app.include_router(auth_router.router)
app.include_router(backup.router)
app.include_router(reports_router.router)

# Server-rendered UI (dashboard, forms) - mounted last so it doesn't shadow API paths
app.include_router(ui.router)


@app.get("/health")
def health():
    return {"status": "healthy"}
