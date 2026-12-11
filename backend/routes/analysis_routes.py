"""Code analysis and AI correction API routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from database import get_db
from schemas.api_schemas import (
    AnalysisResponse,
    CodeRequest,
    CorrectionRequest,
    CorrectionResponse,
)
from services import ai_service, code_analyzer, correction_service, submission_service

router = APIRouter(prefix="/api/code", tags=["Analysis & Correction"])


@router.post("/analyze", response_model=AnalysisResponse)
def analyze_code(payload: CodeRequest, db: Session = Depends(get_db)):
    """Run real compiler/static analysis and Gemini AI error explanations."""
    static_result = code_analyzer.run_static_analysis(payload.language, payload.code)
    diagnostics = static_result["diagnostics"]
    compiler_output = static_result["compiler_output"]

    ai_enrichment = ai_service.enrich_analysis_with_ai(
        language=payload.language,
        code=payload.code,
        diagnostics=diagnostics,
        compiler_output=compiler_output,
    )

    issue_updates = ai_enrichment.get("issue_updates", {})
    for diag in diagnostics:
        upd = issue_updates.get(diag["id"])
        if isinstance(upd, dict):
            if upd.get("explanation"):
                diag["explanation"] = upd["explanation"]
            if upd.get("reason"):
                diag["reason"] = upd["reason"]
            if upd.get("suggested_correction"):
                diag["suggested_correction"] = upd["suggested_correction"]

    # Append AI-spotted likely logical issues (clearly tagged as heuristic AI review)
    code_lines = payload.code.splitlines()
    for idx, logic_item in enumerate(ai_enrichment.get("logical_issues", [])):
        if not isinstance(logic_item, dict):
            continue
        line_no = logic_item.get("line")
        snippet = (
            code_lines[line_no - 1]
            if isinstance(line_no, int) and 1 <= line_no <= len(code_lines)
            else None
        )
        diagnostics.append(
            {
                "id": f"ai-logic-{idx}",
                "category": "Logical Error",
                "severity": "warning",
                "source": "gemini-ai",
                "title": str(logic_item.get("title") or "Potential Logical Issue"),
                "line": line_no if isinstance(line_no, int) else None,
                "column": None,
                "original_message": "AI heuristic logic review",
                "explanation": str(logic_item.get("explanation") or ""),
                "reason": str(logic_item.get("reason") or ""),
                "suggested_correction": str(logic_item.get("suggested_correction") or ""),
                "code_snippet": snippet,
            }
        )

    error_count = sum(1 for d in diagnostics if d.get("severity") == "error")
    warning_count = sum(1 for d in diagnostics if d.get("severity") != "error")
    status = "clean" if len(diagnostics) == 0 else "issues_detected"

    summary = ai_enrichment.get("summary")
    if not summary:
        if len(diagnostics) == 0:
            summary = f"No syntax, compiler, or static-analysis issues detected in {payload.language.upper()} code."
        else:
            summary = (
                f"Detected {error_count} error(s) and {warning_count} warning(s) "
                f"using real {payload.language.upper()} diagnostics."
            )

    primary_category = diagnostics[0]["category"] if diagnostics else None
    logical_note = (
        "Note: Logical errors depend on intended program behavior and cannot be guaranteed 100% automatically; "
        "AI heuristic review highlights likely logic bugs alongside deterministic compiler/static checks."
    )

    response_data = {
        "language": payload.language,
        "status": status,
        "error_count": error_count,
        "warning_count": warning_count,
        "summary": summary,
        "compiler_output": compiler_output,
        "diagnostics": diagnostics,
        "logical_review_note": logical_note,
        "metrics": static_result["metrics"],
        "ai_status": ai_enrichment.get("ai_status", "skipped"),
        "ai_message": ai_enrichment.get("ai_message"),
    }

    submission_id = payload.submission_id
    if payload.save_submission:
        sub = submission_service.upsert_submission(
            db,
            submission_id=payload.submission_id,
            language=payload.language,
            code=payload.code,
            filename=payload.filename,
            analysis_data=response_data,
            status="analyzed_clean" if error_count == 0 else "analyzed_issues",
            error_count=len(diagnostics),
            primary_error_category=primary_category,
        )
        submission_id = sub.id

    response_data["submission_id"] = submission_id
    return response_data


@router.post("/correct", response_model=CorrectionResponse)
def correct_code(payload: CorrectionRequest, db: Session = Depends(get_db)):
    """Generate and compiler-validate an AI code correction without modifying original code."""
    result = correction_service.generate_and_validate_correction(
        language=payload.language,
        code=payload.code,
        diagnostics=payload.diagnostics,
        compiler_output=payload.compiler_output,
        detail_level=payload.detail_level,
    )

    submission_id = payload.submission_id
    if payload.save_submission and result.get("corrected_code"):
        sub = submission_service.upsert_submission(
            db,
            submission_id=payload.submission_id,
            language=payload.language,
            code=payload.code,
            filename=payload.filename,
            corrected_code=result["corrected_code"],
            status="corrected" if result["is_executable"] else "correction_invalid",
        )
        submission_id = sub.id

    result["submission_id"] = submission_id
    return result
