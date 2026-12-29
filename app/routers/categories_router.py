"""Product categories, editable in Settings while they are being settled:
add, rename (products follow), reorder, set Lighting / Automation and the quote
type code, remove (its products move to another category first)."""
import json
import re
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import auth, categories, models
from app.database import get_db
from app.utils import log_activity

router = APIRouter(prefix="/categories", tags=["Categories"])


@router.get("/")
def list_categories(db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)):
    categories.refresh(db, force=True)
    counts = dict(db.query(models.Product.category, func.count(models.Product.id)).group_by(models.Product.category).all())
    return [{**c, "products": counts.get(c["name"], 0)} for c in categories.config()]


class CatIn(BaseModel):
    name: str
    old_name: Optional[str] = None  # set when renaming
    division: str = "lighting"
    code: str = ""


class RemoveIn(BaseModel):
    name: str
    move_to: Optional[str] = None


class CatsIn(BaseModel):
    items: List[CatIn]
    removed: List[RemoveIn] = []


@router.put("/")
def save_categories(payload: CatsIn, db: Session = Depends(get_db), user: models.User = Depends(auth.require_admin)):
    categories.refresh(db, force=True)
    items, seen = [], set()
    for c in payload.items:
        name = " ".join(c.name.split())[:120]
        if not name:
            raise HTTPException(status_code=400, detail="A category has no name")
        if name.lower() in seen:
            raise HTTPException(status_code=400, detail=f"{name} is in the list twice")
        seen.add(name.lower())
        code = re.sub(r"[^A-Z0-9]", "", c.code.upper())[:4]
        items.append({"name": name, "old": (c.old_name or "").strip(), "division": "automation" if c.division == "automation" else "lighting", "code": code})
    names = {i["name"] for i in items}
    changed = []
    # renames: products and datasheets follow
    for i in items:
        if i["old"] and i["old"] != i["name"]:
            n = db.query(models.Product).filter(models.Product.category == i["old"]).update({"category": i["name"]}, synchronize_session=False)
            db.query(models.Datasheet).filter(models.Datasheet.category == i["old"]).update({"category": i["name"]}, synchronize_session=False)
            changed.append(f"{i['old']} → {i['name']} ({n} products)")
    # removed: their products move to another category first
    for r in payload.removed:
        if r.name in names:
            continue
        n = db.query(models.Product).filter(models.Product.category == r.name).count()
        if n:
            if not r.move_to or r.move_to not in names:
                raise HTTPException(status_code=400, detail=f"{r.name} has {n} products: choose where they go")
            db.query(models.Product).filter(models.Product.category == r.name).update({"category": r.move_to}, synchronize_session=False)
        changed.append(f"removed {r.name}" + (f" ({n} products to {r.move_to})" if n else ""))
    row = db.get(models.AppSetting, categories.SETTING_KEY) or models.AppSetting(key=categories.SETTING_KEY)
    row.value = json.dumps([{k: i[k] for k in ("name", "division", "code")} for i in items])
    db.add(row)
    log_activity(db, user.username, "settings", None, "Product categories", "updated", "; ".join(changed)[:500])
    db.commit()
    categories.refresh(db, force=True)
    return list_categories(db, user)
