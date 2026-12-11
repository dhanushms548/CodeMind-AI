"""Program execution route using isolated Docker or explicit local subprocess sandbox."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from database import get_db
from schemas.api_schemas import ExecuteRequest, ExecutionResponse
from services import code_executor, submission_service

router = APIRouter(prefix="/api/code", tags=["Execution"])


@router.post("/execute", response_model=ExecutionResponse)
def execute_program(payload: ExecuteRequest, db: Session = Depends(get_db)):
    """Compile (if required) and execute submitted code in an isolated workspace."""
    result = code_executor.execute_code(
        language=payload.language,
        code=payload.code,
        stdin_data=payload.stdin_data,
    )

    submission_id = payload.submission_id
    if payload.save_submission and result["status"] not in {"sandbox_unavailable"}:
        sub = submission_service.upsert_submission(
            db,
            submission_id=payload.submission_id,
            language=payload.language,
            code=payload.code,
            filename=payload.filename,
            corrected_code=payload.code if payload.is_corrected_code else None,
            execution_data=result,
            status=f"executed_{result['status']}",
            execution_time_ms=result.get("execution_time_ms"),
            update_original_code=not payload.is_corrected_code,
        )
        submission_id = sub.id

    result["submission_id"] = submission_id

    if result["status"] in {"sandbox_unavailable", "compiler_missing"}:
        return JSONResponse(status_code=503, content=result)
    return result
