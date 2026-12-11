"""Reports and analytics routes backed by real SQLite submission records."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from database import get_db
from schemas.api_schemas import ReportSummaryResponse
from services import submission_service

router = APIRouter(prefix="/api/reports", tags=["Reports"])


@router.get("/summary", response_model=ReportSummaryResponse)
def get_reports_summary(db: Session = Depends(get_db)):
    """Return real usage, execution, and error-category statistics from SQLite."""
    return submission_service.build_report_summary(db)
