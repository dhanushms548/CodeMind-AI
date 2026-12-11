"""SQLAlchemy model for code submissions, analysis, and execution history."""

from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import Column, DateTime, Float, Integer, String, Text

from database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Submission(Base):
    """Stores submitted code, analysis diagnostics, AI corrections, and execution results."""

    __tablename__ = "submissions"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    language = Column(String(20), nullable=False, index=True)
    filename = Column(String(120), nullable=True)
    original_code = Column(Text, nullable=False)
    corrected_code = Column(Text, nullable=True)
    analysis_json = Column(Text, nullable=True)
    execution_json = Column(Text, nullable=True)
    status = Column(String(40), nullable=False, default="saved", index=True)
    error_count = Column(Integer, nullable=False, default=0)
    primary_error_category = Column(String(64), nullable=True, index=True)
    execution_time_ms = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, index=True)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )
