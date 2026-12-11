
"""Gemini AI integration service using the official Google Gen AI SDK."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from google import genai
from google.genai import types

from config import settings


def is_ai_configured() -> bool:
    key = settings.gemini_api_key
    return bool(key and key != "your_gemini_api_key_here" and len(key) > 10)


def _get_client() -> genai.Client:
    return genai.Client(
        api_key=settings.gemini_api_key,
        http_options=types.HttpOptions(timeout=15000),
    )


FALLBACK_GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-3.5-flash")


def _generate_with_fallback(
    client: genai.Client, contents: Any, config: types.GenerateContentConfig
) -> tuple[Any, str]:
    """Call Gemini generate_content with fallback for unavailable models."""
    candidates = [settings.gemini_model]
    for fallback in FALLBACK_GEMINI_MODELS:
        if fallback not in candidates:
            candidates.append(fallback)

    last_exc: Exception | None = None

    for idx, model_name in enumerate(candidates):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            return response, model_name

        except Exception as exc:
            last_exc = exc
            err_str = str(exc)

            # Retry same model without thinking_config if the model rejects thinking settings
            if (
                ("400" in err_str or "INVALID_ARGUMENT" in err_str)
                and getattr(config, "thinking_config", None) is not None
            ):
                try:
                    response = client.models.generate_content(
                        model=model_name,
                        contents=contents,
                        config=config.model_copy(update={"thinking_config": None}),
                    )
                    return response, model_name
                except Exception as retry_exc:
                    last_exc = retry_exc
                    err_str = str(retry_exc)

            exc_name = type(exc).__name__
            is_retryable = any(
                code in err_str
                for code in (
                    "404",
                    "NOT_FOUND",
                    "429",
                    "RESOURCE_EXHAUSTED",
                    "500",
                    "502",
                    "503",
                    "504",
                    "UNAVAILABLE",
                )
            ) or exc_name in {
                "RemoteProtocolError",
                "ConnectError",
                "ReadError",
                "ConnectTimeout",
                "ReadTimeout",
            }

            if is_retryable and idx + 1 < len(candidates):
                continue

            raise

    if last_exc:
        raise last_exc

    raise RuntimeError("No Gemini model candidates available.")


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()

    fence_match = re.search(
        r"```(?:json)?\s*(\{.*?\})\s*```",
        cleaned,
        re.DOTALL,
    )

    if fence_match:
        cleaned = fence_match.group(1)
    else:
        brace_start = cleaned.find("{")
        brace_end = cleaned.rfind("}")

        if brace_start != -1 and brace_end != -1 and brace_end > brace_start:
            cleaned = cleaned[brace_start:brace_end + 1]

    return json.loads(cleaned)


def enrich_analysis_with_ai(
    language: str,
    code: str,
    diagnostics: list[dict[str, Any]],
    compiler_output: str,
) -> dict[str, Any]:
    """Use Gemini to explain detected compiler/static-analysis errors."""

    if not is_ai_configured():
        return {
            "ai_status": "unconfigured",
            "ai_message": (
                "Gemini API key is not configured. Showing real compiler "
                "and static analysis results. Add GEMINI_API_KEY in "
                "backend/.env to enable AI explanations."
            ),
            "summary": None,
            "issue_updates": {},
            "logical_issues": [],
        }

    prompt = (
        f"You are CodeMind AI, an expert {language.upper()} debugging assistant.\n"
        "Analyze the submitted code and compiler/static-analysis output.\n"
        "Return ONLY valid JSON with this exact structure:\n"
        "{\n"
        '  "summary": "1-2 sentence concise overview",\n'
        '  "issue_updates": {\n'
        '    "<diagnostic_id>": {\n'
        '      "explanation": "clear explanation",\n'
        '      "reason": "why the error occurred",\n'
        '      "suggested_correction": "how to fix it"\n'
        "    }\n"
        "  },\n"
        '  "logical_issues": []\n'
        "}\n\n"
        "Rules:\n"
        "- Do not invent compiler errors.\n"
        "- Include only genuine likely logical errors.\n"
        "- Keep explanations concise and accurate.\n\n"
        f"Language: {language}\n"
        f"Source Code:\n{_number_lines(code)}\n\n"
        f"Compiler Output:\n{compiler_output or '(none)'}\n\n"
        f"Diagnostics:\n{json.dumps(diagnostics, indent=2)}"
    )

    try:
        client = _get_client()

        response, _ = _generate_with_fallback(
            client,
            prompt,
            types.GenerateContentConfig(
                temperature=0.2,
                response_mime_type="application/json",
                max_output_tokens=1500,
                thinking_config=types.ThinkingConfig(
                    thinking_level=types.ThinkingLevel.MINIMAL
                ),
            ),
        )

        data = _extract_json_object(response.text or "{}")

        return {
            "ai_status": "success",
            "ai_message": None,
            "summary": data.get("summary"),
            "issue_updates": data.get("issue_updates", {}) or {},
            "logical_issues": data.get("logical_issues", []) or [],
        }

    except Exception as exc:
        return {
            "ai_status": "error",
            "ai_message": (
                f"AI analysis enrichment unavailable "
                f"({type(exc).__name__}: {str(exc)[:180]}). "
                "Showing compiler/static analysis results."
            ),
            "summary": None,
            "issue_updates": {},
            "logical_issues": [],
        }


def generate_code_correction(
    language: str,
    code: str,
    diagnostics: list[dict[str, Any]],
    compiler_output: str,
    detail_level: str = "detailed",
) -> dict[str, Any]:
    """Generate corrected code without changing the original."""

    if not is_ai_configured():
        return {
            "ai_status": "unconfigured",
            "ai_message": (
                "Gemini API key is not configured. "
                "Add GEMINI_API_KEY in backend/.env."
            ),
            "corrected_code": None,
            "correction_explanation": "",
            "changes_summary": [],
        }

    detail_note = (
        "Provide a detailed correction explanation."
        if detail_level == "detailed"
        else "Keep the correction explanation brief."
    )

    prompt = (
        f"You are CodeMind AI, a senior {language.upper()} software engineer.\n"
        "Fix syntax, compilation, runtime, reference, memory, import, "
        "and clear logical errors.\n"
        "Preserve the user's intended logic and structure.\n"
        f"{detail_note}\n\n"
        "Return ONLY valid JSON:\n"
        "{\n"
        '  "corrected_code": "complete runnable corrected code",\n'
        '  "correction_explanation": "explanation of fixes",\n'
        '  "changes_summary": ["change 1", "change 2"]\n'
        "}\n\n"
        f"Language: {language}\n"
        f"Original Code:\n{_number_lines(code)}\n\n"
        f"Compiler Output:\n{compiler_output or '(none)'}\n\n"
        f"Diagnostics:\n{json.dumps(diagnostics, indent=2)}"
    )

    try:
        client = _get_client()

        response, _ = _generate_with_fallback(
            client,
            prompt,
            types.GenerateContentConfig(
                temperature=0.15,
                response_mime_type="application/json",
                max_output_tokens=3000,
                thinking_config=types.ThinkingConfig(
                    thinking_level=types.ThinkingLevel.MINIMAL
                ),
            ),
        )

        data = _extract_json_object(response.text or "{}")
        corrected = data.get("corrected_code")

        if isinstance(corrected, str):
            fence = re.match(
                r"^```[^\n]*\r?\n(.*?)\r?\n```$",
                corrected.strip(),
                re.DOTALL,
            )
            if fence:
                corrected = fence.group(1)

        return {
            "ai_status": "success",
            "ai_message": None,
            "corrected_code": corrected,
            "correction_explanation": data.get("correction_explanation", ""),
            "changes_summary": data.get("changes_summary", []) or [],
        }

    except Exception as exc:
        return {
            "ai_status": "error",
            "ai_message": (
                f"AI code correction failed "
                f"({type(exc).__name__}: {str(exc)[:200]})."
            ),
            "corrected_code": None,
            "correction_explanation": "",
            "changes_summary": [],
        }


def chat_with_context(
    message: str,
    history: list[dict[str, str]],
    context: dict[str, Any],
    detail_level: str = "detailed",
) -> dict[str, Any]:
    """Chat with Gemini using the active workspace context."""

    now_iso = datetime.now(timezone.utc).isoformat()

    code = (context.get("code") or "").strip()
    language = context.get("language") or "python"
    diagnostics = context.get("diagnostics") or []
    corrected_code = context.get("corrected_code")
    execution_output = context.get("execution_output")

    context_summary = {
        "language": language,
        "has_code": bool(code),
        "code_lines": len(code.splitlines()) if code else 0,
        "diagnostics_count": len(diagnostics),
        "has_corrected_code": bool(corrected_code),
        "has_execution_output": bool(execution_output),
    }

    if not is_ai_configured():
        return {
            "reply": "Gemini API key is not configured. Check backend/.env.",
            "ai_status": "unconfigured",
            "model": None,
            "context_attached": context_summary,
            "timestamp": now_iso,
        }

    system_instruction = (
        "You are CodeMind AI Assistant, an expert programming tutor "
        "and debugging assistant.\n"
        "You automatically receive the active editor code, language, "
        "diagnostics, corrected code, and execution output.\n"
        "Never ask the user to paste code already present in context.\n"
        "Use clear, accurate and concise explanations.\n"
        "Format code examples using Markdown code blocks.\n"
        + (
            "Explain important steps clearly for learning."
            if detail_level == "detailed"
            else "Keep answers brief and directly actionable."
        )
    )

    context_parts = [
        f"=== ACTIVE WORKSPACE CONTEXT ===\nLanguage: {language}"
    ]

    if code:
        context_parts.append(
            f"Current Source Code:\n```{language}\n{code}\n```"
        )
    else:
        context_parts.append("Current Source Code: (editor is empty)")

    if diagnostics:
        context_parts.append(
            f"Detected Errors:\n{json.dumps(diagnostics[:10])}"
        )

    if corrected_code:
        context_parts.append(
            f"Latest Corrected Code:\n```{language}\n{corrected_code}\n```"
        )

    if execution_output:
        context_parts.append(
            f"Latest Execution Result:\n{str(execution_output)[:3000]}"
        )

    context_block = "\n\n".join(context_parts)

    contents: list[types.Content] = [
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=context_block)],
        ),
        types.Content(
            role="model",
            parts=[
                types.Part.from_text(
                    text="Understood. I have your active workspace context."
                )
            ],
        ),
    ]

    # Send only the most recent 6 messages to reduce request size.
    for item in history[-6:]:
        role = "user" if item.get("role") == "user" else "model"
        history_text = (item.get("content") or "").strip()

        if history_text:
            contents.append(
                types.Content(
                    role=role,
                    parts=[types.Part.from_text(text=history_text[:3000])],
                )
            )

    contents.append(
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=message)],
        )
    )

    try:
        client = _get_client()

        response, used_model = _generate_with_fallback(
            client,
            contents,
            types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=0.35,
                max_output_tokens=800,
                thinking_config=types.ThinkingConfig(
                    thinking_level=types.ThinkingLevel.MINIMAL
                ),
            ),
        )

        reply_text = (
            (response.text or "").strip()
            or "I received an empty response. Please try again."
        )

        return {
            "reply": reply_text,
            "ai_status": "success",
            "model": used_model,
            "context_attached": context_summary,
            "timestamp": now_iso,
        }

    except Exception as exc:
        return {
            "reply": (
                f"Unable to reach Gemini AI right now "
                f"({type(exc).__name__}: {str(exc)[:220]}).\n"
                "Please verify your API key, internet connection, and API quota."
            ),
            "ai_status": "error",
            "model": settings.gemini_model,
            "context_attached": context_summary,
            "timestamp": now_iso,
        }


def _number_lines(code: str) -> str:
    return "\n".join(
        f"{i:3d} | {line}"
        for i, line in enumerate(code.splitlines(), start=1)
    )
