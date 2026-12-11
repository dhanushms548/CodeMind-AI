"""GitHub OAuth, safe source packaging, and repository publishing helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import stat
from dataclasses import dataclass
from io import BytesIO
from typing import Any
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, UploadFile
from sqlalchemy.orm import Session

from config import settings
from models.github_connection import GitHubConnection
from models.submission import Submission

MAX_ARCHIVE_BYTES = 10 * 1024 * 1024
MAX_EXPANDED_BYTES = 50 * 1024 * 1024
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_FILE_COUNT = 200
SKIP_DIRECTORIES = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "virtualenv",
    "env",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "target",
    "coverage",
    ".idea",
    ".vscode",
}
SKIP_FILENAMES = {
    ".npmrc",
    ".pypirc",
    "id_rsa",
    "id_ed25519",
    "credentials",
    "credentials.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
}
SKIP_SUFFIXES = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".pyc",
}
SECRET_PATTERNS = (
    re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(rb"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(
        rb"""(?i)(?:api[_-]?key|client[_-]?secret|password|passwd|secret|access[_-]?token)\s*[:=]\s*["']?[A-Za-z0-9._/+={}-]{8,}["']?"""
    ),
)
WINDOWS_RESERVED_NAMES = re.compile(
    r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$",
    re.IGNORECASE,
)
GITIGNORE_CONTENT = """# CodeMind AI safety defaults
.env
.env.*
!.env.example
*.pem
*.key
*.p12
*.pfx
*.sqlite
*.sqlite3
*.db
__pycache__/
*.py[cod]
.venv/
venv/
env/
node_modules/
dist/
build/
target/
.git/
"""


@dataclass(frozen=True)
class SourceFile:
    path: str
    content: bytes


@dataclass(frozen=True)
class SourceBundle:
    files: tuple[SourceFile, ...]
    skipped: tuple[dict[str, str], ...]
    preview_hash: str


def _fernet() -> Fernet:
    key = settings.github_token_encryption_key
    if not key:
        raise HTTPException(
            status_code=503,
            detail="GitHub token encryption is not configured on the backend.",
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise HTTPException(
            status_code=503,
            detail="GitHub token encryption configuration is invalid.",
        ) from exc


def encrypt_access_token(token: str) -> str:
    return _fernet().encrypt(token.encode("utf-8")).decode("ascii")


def decrypt_access_token(encrypted_token: str) -> str:
    try:
        return _fernet().decrypt(encrypted_token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeEncodeError, UnicodeDecodeError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Stored GitHub credentials could not be decrypted. Reconnect GitHub.",
        ) from exc


def get_connection(db: Session) -> tuple[GitHubConnection, str]:
    connection = db.get(GitHubConnection, 1)
    if connection is None:
        raise HTTPException(status_code=401, detail="Connect a GitHub account first.")
    return connection, decrypt_access_token(connection.encrypted_access_token)


def save_connection(db: Session, username: str, access_token: str) -> None:
    connection = db.get(GitHubConnection, 1)
    if connection is None:
        connection = GitHubConnection(
            id=1,
            username=username,
            encrypted_access_token=encrypt_access_token(access_token),
        )
        db.add(connection)
    else:
        connection.username = username
        connection.encrypted_access_token = encrypt_access_token(access_token)
    db.commit()


def revoke_connection(db: Session) -> None:
    connection, token = get_connection(db)
    if not settings.github_oauth_client_id or not settings.github_oauth_client_secret:
        raise HTTPException(
            status_code=503,
            detail="GitHub OAuth credentials are not configured; reconnect settings before disconnecting.",
        )
    with httpx.Client(
        timeout=15,
        auth=(settings.github_oauth_client_id, settings.github_oauth_client_secret),
    ) as client:
        response = client.delete(
            f"https://api.github.com/applications/{settings.github_oauth_client_id}/grant",
            headers={"Accept": "application/vnd.github+json"},
            json={"access_token": token},
        )
        if response.is_error:
            _check_github_response(response)
    db.delete(connection)
    db.commit()


def _safe_path(raw_path: str) -> tuple[str | None, str | None]:
    if not raw_path or "\x00" in raw_path or "\\" in raw_path:
        return None, "Unsafe path"
    parts = raw_path.split("/")
    if raw_path.startswith("/") or any(part in {"", ".", ".."} for part in parts):
        return None, "Unsafe path"
    if re.match(r"^[A-Za-z]:", parts[0]):
        return None, "Unsafe path"
    if any(
        part.endswith((".", " "))
        or WINDOWS_RESERVED_NAMES.fullmatch(part)
        or any(char in '<>:"|?*' or ord(char) < 32 for char in part)
        for part in parts
    ):
        return None, "Unsafe path"

    lowered_parts = [part.casefold() for part in parts]
    if any(part in SKIP_DIRECTORIES for part in lowered_parts):
        return None, "Generated, VCS, or environment directory"

    basename = lowered_parts[-1]
    if basename == ".env" or basename.startswith(".env.") or basename in SKIP_FILENAMES:
        return None, "Sensitive configuration or credential file"
    if basename.endswith((".example", ".sample", ".template")) and basename.startswith(".env"):
        return None, "Environment template file"
    if any(basename.endswith(suffix) for suffix in SKIP_SUFFIXES):
        return None, "Sensitive or generated file type"
    if basename in {".ds_store", "thumbs.db"} or basename.startswith("~$"):
        return None, "Operating-system generated file"
    return "/".join(parts), None


def _contains_secret(content: bytes) -> bool:
    return any(pattern.search(content) for pattern in SECRET_PATTERNS)


def _read_zip(raw_zip: bytes) -> tuple[list[SourceFile], list[dict[str, str]]]:
    if not raw_zip:
        raise HTTPException(status_code=400, detail="Uploaded ZIP file is empty.")
    if len(raw_zip) > MAX_ARCHIVE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"ZIP exceeds the {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB upload limit.",
        )

    try:
        archive = ZipFile(BytesIO(raw_zip))
    except (BadZipFile, OSError) as exc:
        raise HTTPException(status_code=400, detail="The uploaded file is not a valid ZIP archive.") from exc

    files: list[SourceFile] = []
    skipped: list[dict[str, str]] = []
    seen_paths: set[str] = set()
    with archive:
        members = [member for member in archive.infolist() if not member.is_dir()]
        if len(members) > MAX_FILE_COUNT:
            raise HTTPException(
                status_code=413,
                detail=f"ZIP contains more than {MAX_FILE_COUNT} files.",
            )
        expanded_size = sum(member.file_size for member in members)
        if expanded_size > MAX_EXPANDED_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Expanded ZIP content exceeds {MAX_EXPANDED_BYTES // (1024 * 1024)} MB.",
            )

        actual_expanded_size = 0
        for member in members:
            path, reason = _safe_path(member.filename)
            if reason:
                skipped.append({"path": member.filename[:240], "reason": reason})
                continue
            path_key = (path or "").casefold()
            if path_key in seen_paths:
                skipped.append({"path": path or member.filename[:240], "reason": "Duplicate file path"})
                continue
            seen_paths.add(path_key)
            mode = (member.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode):
                skipped.append({"path": path or member.filename[:240], "reason": "Symbolic links are not published"})
                continue
            if member.file_size > MAX_FILE_BYTES:
                skipped.append(
                    {"path": path or member.filename[:240], "reason": "File exceeds the per-file size limit"}
                )
                continue
            try:
                with archive.open(member) as stream:
                    content = stream.read(MAX_FILE_BYTES + 1)
            except (BadZipFile, RuntimeError, OSError) as exc:
                skipped.append({"path": path or member.filename[:240], "reason": "Unreadable or encrypted ZIP entry"})
                continue
            actual_expanded_size += len(content)
            if actual_expanded_size > MAX_EXPANDED_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"Expanded ZIP content exceeds {MAX_EXPANDED_BYTES // (1024 * 1024)} MB.",
                )
            if len(content) > MAX_FILE_BYTES or len(content) != member.file_size:
                skipped.append({"path": path or member.filename[:240], "reason": "File size did not match ZIP metadata"})
                continue
            if _contains_secret(content):
                skipped.append({"path": path or member.filename[:240], "reason": "Possible secret detected"})
                continue
            files.append(SourceFile(path=path or "", content=content))

    return files, skipped


def _make_readme(project_name: str, files: list[SourceFile]) -> bytes:
    safe_project_name = re.sub(r"[\r\n`#]", " ", project_name).strip() or "CodeMind Project"
    extensions = {source.path.rsplit(".", 1)[-1].lower() for source in files if "." in source.path}
    language_names = {
        "py": "Python",
        "java": "Java",
        "c": "C",
        "h": "C/C++ headers",
        "js": "JavaScript",
        "jsx": "JavaScript/React",
        "ts": "TypeScript",
        "tsx": "TypeScript/React",
        "html": "HTML",
        "css": "CSS",
        "json": "JSON",
        "md": "Markdown",
    }
    languages = sorted({language_names[ext] for ext in extensions if ext in language_names})
    language_line = ", ".join(languages) if languages else "Mixed project files"
    text = (
        f"# {safe_project_name}\n\n"
        "Published with CodeMind AI.\n\n"
        f"Detected project languages: {language_line}.\n\n"
        "## Project files\n\n"
        + "\n".join(
            f"- `{source.path.replace('`', '')}`"
            for source in sorted(files, key=lambda item: item.path)
        )
        + "\n"
    )
    return text.encode("utf-8")


def build_bundle(
    *,
    project_name: str,
    submission: Submission | None = None,
    raw_zip: bytes | None = None,
) -> SourceBundle:
    if (submission is None) == (raw_zip is None):
        raise HTTPException(status_code=400, detail="Provide either one saved submission or one project ZIP.")

    if submission is not None:
        filename = submission.filename or {
            "python": "main.py",
            "java": "Main.java",
            "c": "main.c",
        }.get(submission.language, "source.txt")
        path, reason = _safe_path(filename)
        if reason:
            raise HTTPException(status_code=400, detail=f"Saved filename cannot be published: {reason}.")
        content = submission.original_code.encode("utf-8")
        if len(content) > MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail="Saved source exceeds the 2 MB per-file limit.")
        if _contains_secret(content):
            raise HTTPException(status_code=400, detail="Saved source contains a possible secret and cannot be published.")
        files = [SourceFile(path=path or "", content=content)]
        skipped: list[dict[str, str]] = []
    else:
        files, skipped = _read_zip(raw_zip or b"")

    if not files:
        raise HTTPException(status_code=400, detail="No publishable files remain after safety filtering.")

    paths = {source.path.casefold(): index for index, source in enumerate(files)}
    readme_path = paths.get("readme.md")
    if readme_path is None:
        files.append(SourceFile(path="README.md", content=_make_readme(project_name, files)))
    gitignore_path = paths.get(".gitignore")
    if gitignore_path is None:
        files.append(SourceFile(path=".gitignore", content=GITIGNORE_CONTENT.encode("utf-8")))
    else:
        existing = files[gitignore_path].content.decode("utf-8", errors="replace")
        files[gitignore_path] = SourceFile(
            path=files[gitignore_path].path,
            content=(existing.rstrip() + "\n\n" + GITIGNORE_CONTENT).encode("utf-8"),
        )

    manifest = [
        {"path": item.path, "sha256": hashlib.sha256(item.content).hexdigest()}
        for item in sorted(files, key=lambda entry: entry.path)
    ]
    preview_hash = hashlib.sha256(
        json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return SourceBundle(tuple(files), tuple(skipped), preview_hash)


def _headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _check_github_response(response: httpx.Response) -> dict[str, Any]:
    if response.is_error:
        try:
            message = response.json().get("message", "GitHub API request failed.")
        except (ValueError, AttributeError):
            message = "GitHub API request failed."
        raise HTTPException(
            status_code=502,
            detail=f"GitHub API error ({response.status_code}): {str(message)[:240]}",
        )
    try:
        body = response.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="GitHub returned an invalid response.") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=502, detail="GitHub returned an invalid response.")
    return body


def exchange_oauth_code(code: str) -> tuple[str, str]:
    client_id = settings.github_oauth_client_id
    client_secret = settings.github_oauth_client_secret
    if not client_id or not client_secret or not settings.github_oauth_callback_url:
        raise HTTPException(status_code=503, detail="GitHub OAuth is not configured on the backend.")

    with httpx.Client(timeout=15) as client:
        response = client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            json={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "redirect_uri": settings.github_oauth_callback_url,
            },
        )
        body = _check_github_response(response)
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise HTTPException(status_code=502, detail="GitHub OAuth did not return an access token.")
        user_response = client.get(
            "https://api.github.com/user",
            headers=_headers(token),
        )
        user = _check_github_response(user_response)
        username = user.get("login")
        if not isinstance(username, str) or not username:
            raise HTTPException(status_code=502, detail="GitHub did not return an account name.")
    return username, token


def create_repository(token: str, name: str, private: bool, description: str) -> dict[str, str]:
    with httpx.Client(timeout=20) as client:
        response = client.post(
            "https://api.github.com/user/repos",
            headers=_headers(token),
            json={
                "name": name,
                "description": description,
                "private": private,
                "auto_init": True,
            },
        )
        body = _check_github_response(response)
    fields = ("full_name", "name", "html_url", "default_branch")
    if not all(isinstance(body.get(field), str) and body[field] for field in fields):
        raise HTTPException(status_code=502, detail="GitHub created a repository but returned incomplete details.")
    return {field: body[field] for field in fields}


def publish_bundle(
    token: str,
    *,
    owner: str,
    repository: str,
    bundle: SourceBundle,
) -> str:
    base = f"https://api.github.com/repos/{owner}/{repository}"
    headers = _headers(token)
    with httpx.Client(timeout=30) as client:
        repo_response = client.get(base, headers=headers)
        repo_data = _check_github_response(repo_response)
        if repo_data.get("full_name", "").casefold() != f"{owner}/{repository}".casefold():
            raise HTTPException(status_code=400, detail="Repository identity did not match the requested destination.")
        branch = repo_data.get("default_branch")
        if not isinstance(branch, str) or not branch:
            raise HTTPException(status_code=502, detail="GitHub did not return the repository default branch.")

        ref = _check_github_response(
            client.get(f"{base}/git/ref/heads/{quote(branch, safe='/')}", headers=headers)
        )
        parent_sha = ref.get("object", {}).get("sha")
        if not isinstance(parent_sha, str):
            raise HTTPException(status_code=502, detail="GitHub did not return the repository head commit.")
        parent_commit = _check_github_response(
            client.get(f"{base}/git/commits/{parent_sha}", headers=headers)
        )
        base_tree = parent_commit.get("tree", {}).get("sha")
        if not isinstance(base_tree, str):
            raise HTTPException(status_code=502, detail="GitHub did not return the repository tree.")

        tree_entries = []
        for source in bundle.files:
            blob = _check_github_response(
                client.post(
                    f"{base}/git/blobs",
                    headers=headers,
                    json={
                        "content": base64.b64encode(source.content).decode("ascii"),
                        "encoding": "base64",
                    },
                )
            )
            sha = blob.get("sha")
            if not isinstance(sha, str):
                raise HTTPException(status_code=502, detail="GitHub did not create a file blob.")
            tree_entries.append(
                {
                    "path": source.path,
                    "mode": "100644",
                    "type": "blob",
                    "sha": sha,
                }
            )

        tree = _check_github_response(
            client.post(
                f"{base}/git/trees",
                headers=headers,
                json={"base_tree": base_tree, "tree": tree_entries},
            )
        )
        tree_sha = tree.get("sha")
        if not isinstance(tree_sha, str):
            raise HTTPException(status_code=502, detail="GitHub did not create a commit tree.")
        commit = _check_github_response(
            client.post(
                f"{base}/git/commits",
                headers=headers,
                json={
                    "message": "Publish project with CodeMind AI",
                    "tree": tree_sha,
                    "parents": [parent_sha],
                },
            )
        )
        commit_sha = commit.get("sha")
        if not isinstance(commit_sha, str):
            raise HTTPException(status_code=502, detail="GitHub did not create a project commit.")
        _check_github_response(
            client.patch(
                f"{base}/git/refs/heads/{quote(branch, safe='/')}",
                headers=headers,
                json={"sha": commit_sha, "force": False},
            )
        )
    return f"https://github.com/{owner}/{repository}/commit/{commit_sha}"


def bundle_to_preview(bundle: SourceBundle) -> dict[str, Any]:
    return {
        "preview_hash": bundle.preview_hash,
        "file_count": len(bundle.files),
        "total_size_bytes": sum(len(item.content) for item in bundle.files),
        "files": [
            {"path": item.path, "size_bytes": len(item.content)}
            for item in sorted(bundle.files, key=lambda entry: entry.path)
        ],
        "skipped_files": list(bundle.skipped),
    }
