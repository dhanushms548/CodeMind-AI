"""Routes for saving code submissions and checking language/file utilities."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from schemas.api_schemas import SaveSubmissionRequest, SubmissionRecord
from services import submission_service
from utils.language_utils import EXTENSION_TO_LANGUAGE

router = APIRouter(prefix="/api/code", tags=["Code"])


@router.post("/save", response_model=SubmissionRecord)
def save_submission(payload: SaveSubmissionRequest, db: Session = Depends(get_db)):
    """Save or update a code submission in SQLite."""
    sub = submission_service.upsert_submission(
        db,
        submission_id=payload.submission_id,
        language=payload.language,
        code=payload.code,
        filename=payload.filename,
        corrected_code=payload.corrected_code,
        status="saved",
    )
    return submission_service.submission_to_dict(sub)


@router.post("/upload")
async def upload_code_file(file: UploadFile = File(...)):
    """Validate and read an uploaded .py, .java, or .c source file."""
    filename = file.filename or ""
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in EXTENSION_TO_LANGUAGE:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file extension. Only .py, .java, and .c files are accepted.",
        )

    raw_bytes = await file.read()
    if not raw_bytes or not raw_bytes.strip():
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(raw_bytes) > settings.max_code_size_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Uploaded file exceeds maximum allowed size ({settings.max_code_size_bytes} bytes).",
        )

    try:
        content = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=400,
            detail="Uploaded file must be valid UTF-8 plain text source code.",
        )

    return {
        "filename": filename,
        "language": EXTENSION_TO_LANGUAGE[ext],
        "code": content,
        "size_bytes": len(raw_bytes),
    }
