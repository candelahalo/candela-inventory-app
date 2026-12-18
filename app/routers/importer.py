"""Import a prepared data file. Admin only. Preview first (nothing saved), then save."""
import json

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app import auth, importer, models
from app.database import get_db

router = APIRouter(prefix="/import", tags=["Import"])


def _load(file):
    raw = file.file.read(5 * 1024 * 1024 + 1)
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="That file is too big for an import file")
    if raw[:2] == b"PK":  # Excel: a list of projects
        try:
            return importer.projects_list(raw, file.filename or "")
        except importer.ImportError_ as e:
            raise HTTPException(status_code=400, detail=str(e))
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail="That isn't an import file (JSON)")


def _run(db, file, user, save):
    data = _load(file)
    try:
        out = importer.run(db, data, user.username)
    except importer.ImportError_ as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        db.rollback()
        raise
    if save:
        db.commit()
    else:
        db.rollback()  # preview: nothing is kept
    out["saved"] = save
    return out


@router.post("/preview")
def preview(file: UploadFile = File(...), db: Session = Depends(get_db),
            current: models.User = Depends(auth.require_admin)):
    return _run(db, file, current, False)


@router.post("/save")
def save(file: UploadFile = File(...), db: Session = Depends(get_db),
         current: models.User = Depends(auth.require_admin)):
    return _run(db, file, current, True)
