"""SQLite persistence and reporting helper service for CodeMind AI."""

from __future__ import annotations

import json
from typing import Any
from sqlalchemy import desc, or_
from sqlalchemy.orm import Session

from models.submission import Submission


def _safe_json_loads(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def submission_to_dict(sub: Submission) -> dict[str, Any]:
    return {
        "id": sub.id,
        "language": sub.language,
        "filename": sub.filename,
        "original_code": sub.original_code,
        "corrected_code": sub.corrected_code,
        "analysis": _safe_json_loads(sub.analysis_json),
        "execution": _safe_json_loads(sub.execution_json),
        "status": sub.status,
        "error_count": sub.error_count,
        "primary_error_category": sub.primary_error_category,
        "execution_time_ms": sub.execution_time_ms,
        "created_at": sub.created_at,
        "updated_at": sub.updated_at,
    }


def upsert_submission(
    db: Session,
    *,
    submission_id: int | None,
    language: str,
    code: str,
    filename: str | None = None,
    corrected_code: str | None = None,
    analysis_data: dict[str, Any] | None = None,
    execution_data: dict[str, Any] | None = None,
    status: str | None = None,
    error_count: int | None = None,
    primary_error_category: str | None = None,
    execution_time_ms: float | None = None,
    update_original_code: bool = True,
) -> Submission:
    sub: Submission | None = None
    if submission_id is not None:
        sub = db.query(Submission).filter(Submission.id == submission_id).first()

    if sub is None:
        sub = Submission(
            language=language,
            filename=filename,
            original_code=code,
            status=status or "saved",
            error_count=error_count or 0,
        )
        db.add(sub)
    else:
        sub.language = language
        if filename is not None:
            sub.filename = filename
        if update_original_code:
            sub.original_code = code

    if corrected_code is not None:
        sub.corrected_code = corrected_code
    if analysis_data is not None:
        sub.analysis_json = json.dumps(analysis_data)
    if execution_data is not None:
        sub.execution_json = json.dumps(execution_data)
    if status is not None:
        sub.status = status
    if error_count is not None:
        sub.error_count = error_count
    if primary_error_category is not None:
        sub.primary_error_category = primary_error_category
    if execution_time_ms is not None:
        sub.execution_time_ms = execution_time_ms

    db.commit()
    db.refresh(sub)
    return sub


def list_submissions(
    db: Session,
    *,
    q: str | None = None,
    language: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    query = db.query(Submission)
    if language and language in {"python", "java", "c"}:
        query = query.filter(Submission.language == language)
    if status:
        query = query.filter(Submission.status == status)
    if q and q.strip():
        like_term = f"%{q.strip()}%"
        query = query.filter(
            or_(
                Submission.original_code.ilike(like_term),
                Submission.filename.ilike(like_term),
                Submission.primary_error_category.ilike(like_term),
                Submission.language.ilike(like_term),
            )
        )

    total = query.count()
    rows = (
        query.order_by(desc(Submission.updated_at), desc(Submission.id))
        .offset(offset)
        .limit(limit)
        .all()
    )
    return total, [submission_to_dict(r) for r in rows]


def build_report_summary(db: Session) -> dict[str, Any]:
    rows = db.query(Submission).order_by(desc(Submission.updated_at)).all()
    total = len(rows)

    language_counts = {"python": 0, "java": 0, "c": 0}
    status_counts: dict[str, int] = {}
    error_categories: dict[str, int] = {}
    successful_executions = 0
    failed_executions = 0
    exec_times: list[float] = []

    for row in rows:
        if row.language in language_counts:
            language_counts[row.language] += 1
        status_counts[row.status] = status_counts.get(row.status, 0) + 1

        exec_data = _safe_json_loads(row.execution_json)
        if exec_data:
            ex_status = exec_data.get("status")
            if ex_status == "success":
                successful_executions += 1
            elif ex_status in {"compilation_error", "runtime_error", "timeout", "compiler_missing"}:
                failed_executions += 1
            if isinstance(exec_data.get("execution_time_ms"), (int, float)):
                exec_times.append(float(exec_data["execution_time_ms"]))

        analysis_data = _safe_json_loads(row.analysis_json)
        if analysis_data and isinstance(analysis_data.get("diagnostics"), list):
            for diag in analysis_data["diagnostics"]:
                cat = diag.get("category")
                if cat:
                    error_categories[cat] = error_categories.get(cat, 0) + 1
        elif row.primary_error_category:
            cat = row.primary_error_category
            error_categories[cat] = error_categories.get(cat, 0) + 1

    avg_exec = round(sum(exec_times) / len(exec_times), 2) if exec_times else None
    recent_activity = [
        {
            "id": r.id,
            "language": r.language,
            "filename": r.filename or f"snippet.{ 'py' if r.language == 'python' else r.language }",
            "status": r.status,
            "error_count": r.error_count,
            "primary_error_category": r.primary_error_category,
            "execution_time_ms": r.execution_time_ms,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }
        for r in rows[:10]
    ]

    return {
        "total_submissions": total,
        "language_counts": language_counts,
        "status_counts": status_counts,
        "successful_executions": successful_executions,
        "failed_executions": failed_executions,
        "error_categories": error_categories,
        "average_execution_time_ms": avg_exec,
        "recent_activity": recent_activity,
    }
