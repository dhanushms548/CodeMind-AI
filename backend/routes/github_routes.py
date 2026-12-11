"""Loopback-only GitHub OAuth and confirmed repository publishing routes."""

from __future__ import annotations

import hmac
import ipaddress
import re
import secrets
from typing import Annotated
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from models.github_connection import GitHubConnection
from models.submission import Submission
from schemas.api_schemas import (
    GitHubPublishResponse,
    GitHubRepositoryResponse,
)
from services import github_service

router = APIRouter(prefix="/api/github", tags=["GitHub Integration"])
OAUTH_STATE_COOKIE = "codemind_github_oauth_state"


def _require_local_request(request: Request, *, check_origin: bool = False) -> None:
    remote_host = request.client.host if request.client else ""
    try:
        is_loopback = ipaddress.ip_address(remote_host).is_loopback
    except ValueError:
        is_loopback = False
    request_host = (request.url.hostname or "").casefold()
    if not is_loopback or request_host not in {"localhost", "127.0.0.1", "::1"}:
        raise HTTPException(
            status_code=403,
            detail="GitHub integration is restricted to the local single-user app.",
        )

    if check_origin:
        origin = request.headers.get("origin", "").rstrip("/")
        if not origin or origin not in {item.rstrip("/") for item in settings.cors_origins}:
            raise HTTPException(status_code=403, detail="Request origin is not allowed.")


async def _build_bundle(
    db: Session,
    *,
    submission_id: int | None,
    file: UploadFile | None,
    project_name: str,
) -> github_service.SourceBundle:
    if (submission_id is None) == (file is None):
        raise HTTPException(
            status_code=400,
            detail="Choose exactly one saved submission or project ZIP.",
        )

    if submission_id is not None:
        submission = db.query(Submission).filter(Submission.id == submission_id).first()
        if submission is None:
            raise HTTPException(status_code=404, detail="Saved submission not found.")
        return github_service.build_bundle(project_name=project_name, submission=submission)

    if not file or not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Select a valid project ZIP file.")
    raw_zip = await file.read(github_service.MAX_ARCHIVE_BYTES + 1)
    if len(raw_zip) > github_service.MAX_ARCHIVE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"ZIP exceeds the {github_service.MAX_ARCHIVE_BYTES // (1024 * 1024)} MB upload limit.",
        )
    return github_service.build_bundle(project_name=project_name, raw_zip=raw_zip)


def _verify_preview(bundle: github_service.SourceBundle, expected_hash: str) -> None:
    if not hmac.compare_digest(bundle.preview_hash, expected_hash):
        raise HTTPException(
            status_code=409,
            detail="The selected files changed after preview. Review the file list again before publishing.",
        )


@router.get("/status")
def github_status(request: Request, db: Session = Depends(get_db)):
    _require_local_request(request)
    connection = db.get(GitHubConnection, 1)
    return {
        "configured": bool(
            settings.github_oauth_client_id
            and settings.github_oauth_client_secret
            and settings.github_oauth_callback_url
            and settings.github_token_encryption_key
        ),
        "connected": connection is not None,
        "username": connection.username if connection else None,
        "local_only": True,
    }


@router.get("/oauth/start")
def start_github_oauth(request: Request):
    _require_local_request(request)
    if not (
        settings.github_oauth_client_id
        and settings.github_oauth_client_secret
        and settings.github_oauth_callback_url
    ):
        raise HTTPException(status_code=503, detail="GitHub OAuth is not configured on the backend.")
    callback_host = urlparse(settings.github_oauth_callback_url).hostname
    if not callback_host or callback_host.casefold() != request.url.hostname.casefold():
        raise HTTPException(
            status_code=503,
            detail="GitHub OAuth callback and API must use the same local hostname.",
        )
    github_service._fernet()

    state = secrets.token_urlsafe(32)
    query = urlencode(
        {
            "client_id": settings.github_oauth_client_id,
            "redirect_uri": settings.github_oauth_callback_url,
            "scope": "repo",
            "state": state,
        }
    )
    response = RedirectResponse(
        f"https://github.com/login/oauth/authorize?{query}",
        status_code=302,
    )
    response.set_cookie(
        OAUTH_STATE_COOKIE,
        state,
        max_age=600,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/api/github/oauth/callback",
    )
    return response


@router.get("/oauth/callback")
def github_oauth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    _require_local_request(request)
    redirect_url = f"{settings.github_frontend_url}/?github="
    state_cookie = request.cookies.get(OAUTH_STATE_COOKIE)
    response_status = "oauth_error"

    if not error and code and state and state_cookie and hmac.compare_digest(state, state_cookie):
        username, token = github_service.exchange_oauth_code(code)
        github_service.save_connection(db, username, token)
        response_status = "connected"
    elif state and state_cookie and not hmac.compare_digest(state, state_cookie):
        response_status = "state_error"
    elif not state or not state_cookie:
        response_status = "state_error"

    response = RedirectResponse(redirect_url + response_status, status_code=303)
    response.delete_cookie(
        OAUTH_STATE_COOKIE,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/api/github/oauth/callback",
    )
    return response


@router.delete("/connection")
def disconnect_github(
    request: Request,
    db: Session = Depends(get_db),
):
    _require_local_request(request, check_origin=True)
    github_service.revoke_connection(db)
    return {"connected": False}


@router.post("/preview")
async def preview_github_publish(
    request: Request,
    project_name: Annotated[str, Form(min_length=1, max_length=100)],
    submission_id: Annotated[int | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    db: Session = Depends(get_db),
):
    _require_local_request(request, check_origin=True)
    github_service.get_connection(db)
    bundle = await _build_bundle(
        db,
        submission_id=submission_id,
        file=file,
        project_name=project_name,
    )
    return github_service.bundle_to_preview(bundle)


@router.post("/repositories", response_model=GitHubRepositoryResponse)
async def create_github_repository(
    request: Request,
    name: Annotated[str, Form(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")],
    preview_hash: Annotated[str, Form(min_length=64, max_length=64)],
    project_name: Annotated[str, Form(min_length=1, max_length=100)],
    confirmed: Annotated[bool, Form()],
    private: Annotated[bool, Form()] = True,
    description: Annotated[str, Form(max_length=350)] = "Published with CodeMind AI.",
    submission_id: Annotated[int | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    db: Session = Depends(get_db),
):
    _require_local_request(request, check_origin=True)
    if not confirmed:
        raise HTTPException(status_code=400, detail="Explicit confirmation is required to create a repository.")
    if name.casefold().endswith(".git") or name in {".", ".."}:
        raise HTTPException(status_code=422, detail="Repository name is not allowed.")

    connection, token = github_service.get_connection(db)
    bundle = await _build_bundle(
        db,
        submission_id=submission_id,
        file=file,
        project_name=project_name,
    )
    _verify_preview(bundle, preview_hash)
    return github_service.create_repository(
        token,
        name,
        private,
        description,
    )


@router.post(
    "/repositories/{repository}/publish",
    response_model=GitHubPublishResponse,
)
async def publish_github_files(
    repository: str,
    request: Request,
    preview_hash: Annotated[str, Form(min_length=64, max_length=64)],
    project_name: Annotated[str, Form(min_length=1, max_length=100)],
    confirmed: Annotated[bool, Form()],
    submission_id: Annotated[int | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    db: Session = Depends(get_db),
):
    _require_local_request(request, check_origin=True)
    if not confirmed:
        raise HTTPException(status_code=400, detail="Explicit confirmation is required to publish files.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repository) or repository.casefold().endswith(".git"):
        raise HTTPException(status_code=422, detail="Repository name is invalid.")

    connection, token = github_service.get_connection(db)
    bundle = await _build_bundle(
        db,
        submission_id=submission_id,
        file=file,
        project_name=project_name,
    )
    _verify_preview(bundle, preview_hash)
    commit_url = github_service.publish_bundle(
        token,
        owner=connection.username,
        repository=repository,
        bundle=bundle,
    )
    return {
        "commit_url": commit_url,
        "published_file_count": len(bundle.files),
        "preview_hash": bundle.preview_hash,
    }
