"""Code correction orchestration and compiler/parser validation service."""

from __future__ import annotations

from typing import Any

from services import ai_service, code_analyzer


def generate_and_validate_correction(
    language: str,
    code: str,
    diagnostics: list[dict[str, Any]] | None = None,
    compiler_output: str = "",
    detail_level: str = "detailed",
) -> dict[str, Any]:
    """
    Generate an AI code correction (if configured) and validate it with the real
    language compiler/parser before marking it executable.
    Never modifies the user's original code.
    """
    # Run fresh static analysis if caller did not supply diagnostics
    if not diagnostics:
        static_res = code_analyzer.run_static_analysis(language, code)
        diagnostics = static_res["diagnostics"]
        if not compiler_output:
            compiler_output = static_res["compiler_output"]

    ai_result = ai_service.generate_code_correction(
        language=language,
        code=code,
        diagnostics=diagnostics or [],
        compiler_output=compiler_output,
        detail_level=detail_level,
    )

    corrected_code = ai_result.get("corrected_code")
    if not corrected_code:
        return {
            "language": language,
            "original_code": code,
            "corrected_code": None,
            "correction_explanation": ai_result.get("correction_explanation", ""),
            "changes_summary": ai_result.get("changes_summary", []),
            "validation_status": "not_generated",
            "validation_diagnostics": [],
            "is_executable": False,
            "ai_status": ai_result.get("ai_status", "unconfigured"),
            "ai_message": ai_result.get("ai_message"),
        }

    is_valid, validation_diags = code_analyzer.validate_code_for_execution(
        language, corrected_code
    )
    return {
        "language": language,
        "original_code": code,
        "corrected_code": corrected_code,
        "correction_explanation": ai_result.get("correction_explanation", ""),
        "changes_summary": ai_result.get("changes_summary", []),
        "validation_status": "valid" if is_valid else "invalid",
        "validation_diagnostics": validation_diags,
        "is_executable": is_valid,
        "ai_status": ai_result.get("ai_status", "success"),
        "ai_message": ai_result.get("ai_message"),
    }
