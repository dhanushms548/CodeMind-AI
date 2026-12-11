"""Pydantic schemas for CodeMind AI REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, field_validator

from config import settings

SupportedLanguage = Literal["python", "java", "c"]


def _validate_non_empty_code(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Source code cannot be empty.")
    encoded = value.encode("utf-8")
    if len(encoded) > settings.max_code_size_bytes:
        raise ValueError(
            f"Source code exceeds maximum allowed size of {settings.max_code_size_bytes} bytes."
        )
    return value


class CodeRequest(BaseModel):
    language: SupportedLanguage
    code: str
    filename: Optional[str] = Field(default=None, max_length=120)
    submission_id: Optional[int] = None
    save_submission: bool = True

    @field_validator("code")
    @classmethod
    def check_code(cls, v: str) -> str:
        return _validate_non_empty_code(v)


class ExecuteRequest(CodeRequest):
    stdin_data: str = Field(default="", max_length=16384)
    is_corrected_code: bool = False


class CorrectionRequest(CodeRequest):
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    compiler_output: str = Field(default="", max_length=32768)
    detail_level: Literal["concise", "detailed"] = "detailed"


class SaveSubmissionRequest(BaseModel):
    language: SupportedLanguage
    code: str
    filename: Optional[str] = Field(default=None, max_length=120)
    corrected_code: Optional[str] = None
    submission_id: Optional[int] = None

    @field_validator("code")
    @classmethod
    def check_code(cls, v: str) -> str:
        return _validate_non_empty_code(v)


class DiagnosticIssue(BaseModel):
    id: str
    category: str
    severity: Literal["error", "warning", "info"] = "error"
    source: str
    title: str
    line: Optional[int] = None
    column: Optional[int] = None
    original_message: str
    explanation: str
    reason: str
    suggested_correction: str
    code_snippet: Optional[str] = None


class StaticMetrics(BaseModel):
    lines_of_code: int = 0
    maintainability_index: Optional[float] = None
    max_cyclomatic_complexity: Optional[int] = None
    security_warnings: int = 0
    tools_used: list[str] = Field(default_factory=list)


class AnalysisResponse(BaseModel):
    submission_id: Optional[int] = None
    language: SupportedLanguage
    status: Literal["clean", "issues_detected"]
    error_count: int
    warning_count: int
    summary: str
    compiler_output: str = ""
    diagnostics: list[DiagnosticIssue] = Field(default_factory=list)
    logical_review_note: Optional[str] = None
    metrics: StaticMetrics = Field(default_factory=StaticMetrics)
    ai_status: Literal["success", "unconfigured", "error", "skipped"] = "skipped"
    ai_message: Optional[str] = None


class ExecutionResponse(BaseModel):
    submission_id: Optional[int] = None
    language: SupportedLanguage
    status: Literal[
        "success",
        "compilation_error",
        "runtime_error",
        "timeout",
        "sandbox_unavailable",
        "compiler_missing",
    ]
    stdout: str = ""
    stderr: str = ""
    compile_output: str = ""
    exit_code: Optional[int] = None
    execution_time_ms: Optional[float] = None
    timed_out: bool = False
    sandbox_mode: str
    is_docker_isolated: bool = False
    security_notice: Optional[str] = None
    setup_instructions: Optional[str] = None


class CorrectionResponse(BaseModel):
    submission_id: Optional[int] = None
    language: SupportedLanguage
    original_code: str
    corrected_code: Optional[str] = None
    correction_explanation: str = ""
    changes_summary: list[str] = Field(default_factory=list)
    validation_status: Literal["valid", "invalid", "not_generated"] = "not_generated"
    validation_diagnostics: list[DiagnosticIssue] = Field(default_factory=list)
    is_executable: bool = False
    ai_status: Literal["success", "unconfigured", "error"] = "unconfigured"
    ai_message: Optional[str] = None


class ChatHistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    timestamp: Optional[str] = None


class ChatContextPayload(BaseModel):
    language: Optional[SupportedLanguage] = None
    code: str = Field(default="", max_length=65536)
    corrected_code: Optional[str] = Field(default=None, max_length=65536)
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    execution_output: Optional[dict[str, Any]] = None


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    history: list[ChatHistoryMessage] = Field(default_factory=list)
    context: ChatContextPayload = Field(default_factory=ChatContextPayload)
    detail_level: Literal["concise", "detailed"] = "detailed"


class ChatResponse(BaseModel):
    reply: str
    ai_status: Literal["success", "unconfigured", "error"]
    model: Optional[str] = None
    context_attached: dict[str, Any] = Field(default_factory=dict)
    timestamp: str


class SubmissionRecord(BaseModel):
    id: int
    language: str
    filename: Optional[str] = None
    original_code: str
    corrected_code: Optional[str] = None
    analysis: Optional[dict[str, Any]] = None
    execution: Optional[dict[str, Any]] = None
    status: str
    error_count: int
    primary_error_category: Optional[str] = None
    execution_time_ms: Optional[float] = None
    created_at: datetime
    updated_at: datetime


class SubmissionListResponse(BaseModel):
    total: int
    items: list[SubmissionRecord]


class ReportSummaryResponse(BaseModel):
    total_submissions: int
    language_counts: dict[str, int]
    status_counts: dict[str, int]
    successful_executions: int
    failed_executions: int
    error_categories: dict[str, int]
    average_execution_time_ms: Optional[float] = None
    recent_activity: list[dict[str, Any]]


class CodeQualityResponse(BaseModel):
    filename: Optional[str] = None
    language: SupportedLanguage
    status: Literal["clean", "issues_detected"]
    error_count: int
    warning_count: int
    ai_suggestion_count: int
    summary: str
    compiler_output: str = ""
    static_diagnostics: list[DiagnosticIssue] = Field(default_factory=list)
    ai_diagnostics: list[DiagnosticIssue] = Field(default_factory=list)
    diagnostics: list[DiagnosticIssue] = Field(default_factory=list)
    metrics: StaticMetrics = Field(default_factory=StaticMetrics)
    ai_status: Literal["success", "unconfigured", "error", "skipped"] = "skipped"
    ai_message: Optional[str] = None


class CodeQualitySkippedFile(BaseModel):
    path: str
    reason: str


class ProjectCodeQualityResponse(BaseModel):
    project_filename: str
    analyzed_file_count: int
    skipped_file_count: int
    total_static_errors: int
    total_static_warnings: int
    total_ai_suggestions: int
    total_security_warnings: int
    files: list[CodeQualityResponse] = Field(default_factory=list)
    skipped_files: list[CodeQualitySkippedFile] = Field(default_factory=list)


class GitHubRepositoryCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    description: str = Field(default="Published with CodeMind AI.", max_length=350)
    private: bool = True
    confirmed: bool = False


class GitHubRepositoryResponse(BaseModel):
    full_name: str
    name: str
    html_url: str
    default_branch: str


class GitHubPublishResponse(BaseModel):
    commit_url: str
    published_file_count: int
    preview_hash: str
