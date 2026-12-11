"""Code Quality orchestration shared by individual and project ZIP analysis."""

from __future__ import annotations

from typing import Any

from services import ai_service, code_analyzer


def analyze_source(language: str, code: str, filename: str | None = None) -> dict[str, Any]:
    """Run existing compiler/static checks, then attach clearly labeled Gemini findings."""
    static_result = code_analyzer.run_static_analysis(language, code)
    static_diagnostics = static_result["diagnostics"]
    compiler_output = static_result["compiler_output"]

    ai_enrichment = ai_service.enrich_analysis_with_ai(
        language=language,
        code=code,
        diagnostics=static_diagnostics,
        compiler_output=compiler_output,
    )

    issue_updates = ai_enrichment.get("issue_updates", {})
    for diagnostic in static_diagnostics:
        update = issue_updates.get(diagnostic["id"])
        if isinstance(update, dict):
            if update.get("explanation"):
                diagnostic["explanation"] = update["explanation"]
            if update.get("reason"):
                diagnostic["reason"] = update["reason"]
            if update.get("suggested_correction"):
                diagnostic["suggested_correction"] = update["suggested_correction"]

    ai_diagnostics: list[dict[str, Any]] = []
    code_lines = code.splitlines()
    for index, item in enumerate(ai_enrichment.get("logical_issues", [])):
        if not isinstance(item, dict):
            continue
        line_no = item.get("line")
        ai_diagnostics.append(
            {
                "id": f"gemini-ai-logic-{index}",
                "category": "AI Suggestion",
                "severity": "warning",
                "source": "gemini-ai",
                "title": str(item.get("title") or "Potential Logical Issue"),
                "line": line_no if isinstance(line_no, int) else None,
                "column": None,
                "original_message": "Gemini AI heuristic code review",
                "explanation": str(item.get("explanation") or ""),
                "reason": str(item.get("reason") or ""),
                "suggested_correction": str(item.get("suggested_correction") or ""),
                "code_snippet": (
                    code_lines[line_no - 1]
                    if isinstance(line_no, int) and 1 <= line_no <= len(code_lines)
                    else None
                ),
            }
        )

    error_count = sum(
        1 for diagnostic in static_diagnostics if diagnostic.get("severity") == "error"
    )
    warning_count = sum(
        1 for diagnostic in static_diagnostics if diagnostic.get("severity") != "error"
    )
    ai_count = len(ai_diagnostics)

    summary = ai_enrichment.get("summary")
    if not summary:
        if len(static_diagnostics) == 0:
            summary = f"No syntax, compiler, or static-analysis issues detected in {language.upper()} code."
        else:
            summary = (
                f"Detected {error_count} static error(s) and {warning_count} "
                f"static warning(s) using real {language.upper()} diagnostics."
            )

    return {
        "filename": filename,
        "language": language,
        "status": "clean" if len(static_diagnostics) == 0 and ai_count == 0 else "issues_detected",
        "error_count": error_count,
        "warning_count": warning_count,
        "ai_suggestion_count": ai_count,
        "summary": summary,
        "compiler_output": compiler_output,
        "static_diagnostics": static_diagnostics,
        "ai_diagnostics": ai_diagnostics,
        "diagnostics": static_diagnostics + ai_diagnostics,
        "metrics": static_result["metrics"],
        "ai_status": ai_enrichment.get("ai_status", "skipped"),
        "ai_message": ai_enrichment.get("ai_message"),
    }
