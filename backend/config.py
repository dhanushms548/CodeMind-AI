"""Application configuration for CodeMind AI backend."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent

# Load backend/.env first, then project root .env if present
load_dotenv(BASE_DIR / ".env")
load_dotenv(PROJECT_ROOT / ".env")


class Settings:
    """Centralized non-hardcoded runtime configuration."""

    APP_NAME: str = "CodeMind AI"
    APP_VERSION: str = "2.0.0"
    APP_DESCRIPTION: str = (
        "AI-Powered Code Review, Error Detection, Correction and Execution System"
    )

    @property
    def gemini_api_key(self) -> str:
        return (
            os.getenv("GEMINI_API_KEY", "").strip()
            or os.getenv("GOOGLE_API_KEY", "").strip()
        )

    @property
    def gemini_model(self) -> str:
        return os.getenv("GEMINI_MODEL", "gemini-3.5-flash").strip() or "gemini-3.5-flash"

    @property
    def database_url(self) -> str:
        default_db = f"sqlite:///{(BASE_DIR / 'codemind.db').as_posix()}"
        return os.getenv("DATABASE_URL", default_db).strip() or default_db

    @property
    def cors_origins(self) -> list[str]:
        raw = os.getenv(
            "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        )
        origins = [o.strip() for o in raw.split(",") if o.strip()]
        return origins or ["http://localhost:5173"]

    @property
    def execution_mode(self) -> str:
        mode = os.getenv("EXECUTION_MODE", "docker").strip().lower()
        return mode if mode in {"docker", "local_subprocess"} else "docker"

    @property
    def docker_sandbox_image(self) -> str:
        return os.getenv("DOCKER_SANDBOX_IMAGE", "codemind-sandbox:latest").strip()

    @property
    def execution_timeout_seconds(self) -> int:
        try:
            val = int(os.getenv("EXECUTION_TIMEOUT_SECONDS", "8"))
            return max(1, min(val, 30))
        except ValueError:
            return 8

    @property
    def docker_memory_limit(self) -> str:
        return os.getenv("DOCKER_MEMORY_LIMIT", "256m").strip()

    @property
    def docker_cpu_limit(self) -> str:
        return os.getenv("DOCKER_CPU_LIMIT", "0.5").strip()

    @property
    def docker_pids_limit(self) -> int:
        try:
            return max(16, int(os.getenv("DOCKER_PIDS_LIMIT", "64")))
        except ValueError:
            return 64

    @property
    def max_code_size_bytes(self) -> int:
        try:
            return max(1024, int(os.getenv("MAX_CODE_SIZE_BYTES", "65536")))
        except ValueError:
            return 65536

    @property
    def max_output_chars(self) -> int:
        return 32768

    @property
    def github_oauth_client_id(self) -> str:
        return (
            os.getenv("GITHUB_OAUTH_CLIENT_ID", "")
            or os.getenv("GITHUB_CLIENT_ID", "")
        ).strip()

    @property
    def github_oauth_client_secret(self) -> str:
        return (
            os.getenv("GITHUB_OAUTH_CLIENT_SECRET", "")
            or os.getenv("GITHUB_CLIENT_SECRET", "")
        ).strip()

    @property
    def github_oauth_callback_url(self) -> str:
        return os.getenv(
            "GITHUB_OAUTH_CALLBACK_URL",
            "http://localhost:8001/api/github/oauth/callback",
        ).strip()

    @property
    def github_frontend_url(self) -> str:
        return os.getenv("GITHUB_FRONTEND_URL", "http://localhost:5173").strip().rstrip("/")

    @property
    def github_token_encryption_key(self) -> str:
        return os.getenv("GITHUB_TOKEN_ENCRYPTION_KEY", "").strip()
        

settings = Settings()
