"""Submission history CRUD routes."""

from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from database import get_db
from models.submission import Submission
from schemas.api_schemas import SubmissionListResponse, SubmissionRecord
from services import submission_service

router = APIRouter(prefix="/api/history", tags=["History"])


@router.get("", response_model=SubmissionListResponse)
def get_history(
    q: Optional[str] = Query(default=None, max_length=120),
    language: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List and search previous code submissions."""
    total, items = submission_service.list_submissions(
        db, q=q, language=language, status=status, limit=limit, offset=offset
    )
    return {"total": total, "items": items}


@router.get("/{submission_id}", response_model=SubmissionRecord)
def get_submission(submission_id: int, db: Session = Depends(get_db)):
    """Fetch a single submission by ID."""
    sub = db.query(Submission).filter(Submission.id == submission_id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Submission not found.")
    return submission_service.submission_to_dict(sub)


@router.delete("/{submission_id}")
def delete_submission(submission_id: int, db: Session = Depends(get_db)):
    """Delete a submission from history."""
    sub = db.query(Submission).filter(Submission.id == submission_id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Submission not found.")
    db.delete(sub)
    db.commit()
    return {"deleted": True, "submission_id": submission_id}
