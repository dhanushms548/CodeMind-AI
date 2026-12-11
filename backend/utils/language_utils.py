"""Language utilities, filename resolution, and sanitized subprocess environments."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

LanguageType = Literal["python", "java", "c"]

LANGUAGE_EXTENSIONS: dict[str, str] = {
    "python": ".py",
    "java": ".java",
    "c": ".c",
}

EXTENSION_TO_LANGUAGE: dict[str, str] = {
    ".py": "python",
    ".java": "java",
    ".c": "c",
}

JAVA_CLASS_PATTERN = re.compile(
    r"\bpublic\s+(?:final\s+|abstract\s+)?class\s+([A-Za-z_][A-Za-z0-9_]*)"
)
JAVA_ANY_CLASS_PATTERN = re.compile(
    r"\bclass\s+([A-Za-z_][A-Za-z0-9_]*)"
)


def extract_java_class_name(code: str) -> str:
    """Detect the public class name (or first class name) for javac filename alignment."""
    public_match = JAVA_CLASS_PATTERN.search(code)
    if public_match:
        return public_match.group(1)
    any_match = JAVA_ANY_CLASS_PATTERN.search(code)
    if any_match:
        return any_match.group(1)
    return "Main"


def build_safe_filename(language: str, code: str, requested_filename: str | None = None) -> str:
    """Return a safe single-segment filename appropriate for the target language."""
    ext = LANGUAGE_EXTENSIONS[language]
    if language == "java":
        class_name = extract_java_class_name(code)
        return f"{class_name}.java"

    if requested_filename:
        stem = Path(requested_filename).stem
        cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", stem).strip("_")
        if cleaned:
            return f"{cleaned[:48]}{ext}"

    return f"main{ext}"


def build_clean_subprocess_env(work_dir: str | Path) -> dict[str, str]:
    """Build a minimal environment dictionary stripping all host secrets and API keys."""
    work_str = str(work_dir)
    clean_env: dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "TEMP": work_str,
        "TMP": work_str,
        "HOME": work_str,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if os.name == "nt":
        for win_key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"):
            val = os.environ.get(win_key)
            if val:
                clean_env[win_key] = val
    return clean_env
