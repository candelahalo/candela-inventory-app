"""Which company a quotation is issued from. Candelaria Light Fittings
Trading LLC for everyone, except customers set to quote as Candela Lighting
and Automation LLC (e.g. Infinia) on their customer page."""

ENTITIES = {
    "candelaria": {"name": "Candelaria Light Fittings Trading LLC",
                   "logo": "app/static/candelaria-logo-doc.png"},
    "candela": {"name": "Candela Lighting and Automation LLC",
                "logo": "app/static/candela-logo-doc.png"},
}
DEFAULT = "candelaria"


def for_quotation(quotation):
    """{"key", "name", "logo"} for a quotation, from its customer."""
    key = getattr(getattr(quotation, "customer", None), "quote_entity", None) or DEFAULT
    if key not in ENTITIES:
        key = DEFAULT
    return {"key": key, **ENTITIES[key]}


# Company details printed in the footer of the detailed quotation layout,
# set in Settings → Company details for quotations (app_settings "entity_details").
DETAIL_FIELDS = ("address", "phone", "email", "website", "trn", "bank_name", "account_name", "iban", "swift")


def all_details(db):
    import json
    from app import models
    row = db.get(models.AppSetting, "entity_details")
    try:
        data = json.loads(row.value) if row and row.value else {}
    except ValueError:
        data = {}
    return {k: {f: str((data.get(k) or {}).get(f) or "") for f in DETAIL_FIELDS} for k in ENTITIES}


def details(db, key):
    return all_details(db).get(key, {f: "" for f in DETAIL_FIELDS})
