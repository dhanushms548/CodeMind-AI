"""Code Quality API routes for individual and project ZIP analysis."""

from __future__ import annotations

import io
import zipfile
from pathlib import PurePosixPath

from fastapi import APIRouter, File, HTTPException, UploadFile

from schemas.api_schemas import (
    CodeQualityResponse,
    CodeRequest,
    ProjectCodeQualityResponse,
)
from services.code_quality_service import analyze_source
from utils.language_utils import EXTENSION_TO_LANGUAGE

router = APIRouter(prefix="/api/code-quality", tags=["Code Quality"])

MAX_ZIP_BYTES = 10 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024
MAX_PROJECT_FILES = 50
SKIPPED_DIRECTORIES = {".git", "__pycache__", "node_modules", "venv", ".venv", "dist", "build"}


@router.post("/analyze", response_model=CodeQualityResponse)
def analyze_individual_code(payload: CodeRequest):
    """Analyze one source file and separate static findings from Gemini suggestions."""
    return analyze_source(payload.language, payload.code, payload.filename)


@router.post("/analyze-project", response_model=ProjectCodeQualityResponse)
async def analyze_project_zip(file: UploadFile = File(...)):
    """Analyze supported source files contained in an uploaded project ZIP."""
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Please upload a ZIP file.")

    raw_zip = await file.read()
    if not raw_zip:
        raise HTTPException(status_code=400, detail="Uploaded ZIP file is empty.")
    if len(raw_zip) > MAX_ZIP_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"ZIP file exceeds the maximum allowed size ({MAX_ZIP_BYTES} bytes).",
        )

    try:
        archive = zipfile.ZipFile(io.BytesIO(raw_zip))
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="The uploaded file is not a valid ZIP archive.")

    file_results: list[dict] = []
    skipped_files: list[dict[str, str]] = []
    supported_count = 0

    with archive:
        for member in archive.infolist():
            if member.is_dir():
                continue

            path = PurePosixPath(member.filename)
            if any(part in SKIPPED_DIRECTORIES for part in path.parts):
                continue

            filename = path.name
            suffix = path.suffix.lower()
            language = EXTENSION_TO_LANGUAGE.get(suffix)
            if not language:
                continue

            supported_count += 1
            if supported_count > MAX_PROJECT_FILES:
                skipped_files.append(
                    {"path": member.filename, "reason": f"Project limit: {MAX_PROJECT_FILES} supported files"}
                )
                continue
            if member.file_size > MAX_FILE_BYTES:
                skipped_files.append(
                    {"path": member.filename, "reason": f"File exceeds {MAX_FILE_BYTES} bytes"}
                )
                continue

            try:
                raw_code = archive.read(member)
                code = raw_code.decode("utf-8")
            except (UnicodeDecodeError, RuntimeError):
                skipped_files.append(
                    {"path": member.filename, "reason": "File is not readable UTF-8 text"}
                )
                continue

            if not code.strip():
                skipped_files.append(
                    {"path": member.filename, "reason": "File is empty"}
                )
                continue

            file_results.append(
                analyze_source(language, code, member.filename)
            )

    total_static_errors = sum(item["error_count"] for item in file_results)
    total_static_warnings = sum(item["warning_count"] for item in file_results)
    total_ai_suggestions = sum(item["ai_suggestion_count"] for item in file_results)
    total_security_warnings = sum(
        item["metrics"].get("security_warnings", 0) for item in file_results
    )

    return {
        "project_filename": file.filename,
        "analyzed_file_count": len(file_results),
        "skipped_file_count": len(skipped_files),
        "total_static_errors": total_static_errors,
        "total_static_warnings": total_static_warnings,
        "total_ai_suggestions": total_ai_suggestions,
        "total_security_warnings": total_security_warnings,
        "files": file_results,
        "skipped_files": skipped_files,
    }
