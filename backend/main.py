"""Main FastAPI entry point for CodeMind AI."""

from __future__ import annotations

from contextlib import asynccontextmanager
import sys
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Ensure backend directory is importable regardless of working directory
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from config import settings  # noqa: E402
from database import init_db  # noqa: E402
from routes.analysis_routes import router as analysis_router  # noqa: E402
from routes.chat_routes import router as chat_router  # noqa: E402
from routes.code_routes import router as code_router  # noqa: E402
from routes.execution_routes import router as execution_router  # noqa: E402
from routes.github_routes import router as github_router  # noqa: E402
from routes.history_routes import router as history_router  # noqa: E402
from routes.quality_routes import router as quality_router  # noqa: E402
from routes.report_routes import router as report_router  # noqa: E402
from services import ai_service, code_executor  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title=settings.APP_NAME,
    description=settings.APP_DESCRIPTION,
    version=settings.APP_VERSION,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(code_router)
app.include_router(analysis_router)
app.include_router(execution_router)
app.include_router(github_router)
app.include_router(chat_router)
app.include_router(history_router)
app.include_router(report_router)
app.include_router(quality_router)


@app.get("/")
def home():
    return {
        "message": "Welcome to CodeMind AI!",
        "status": "Backend is running successfully",
        "version": settings.APP_VERSION,
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "application": settings.APP_NAME,
    }


@app.get("/api/health")
def api_health():
    """Return non-secret system capabilities, AI configuration status, and sandbox readiness."""
    capabilities = code_executor.get_system_capabilities()
    return {
        "status": "healthy",
        "application": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "ai": {
            "configured": ai_service.is_ai_configured(),
            "model": settings.gemini_model,
        },
        "database": {
            "engine": "sqlite",
            "ready": True,
        },
        "execution": capabilities,
    }
