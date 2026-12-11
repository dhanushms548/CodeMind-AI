from __future__ import annotations

import base64
import io
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from database import Base, SessionLocal, engine, init_db  # noqa: E402
from main import app  # noqa: E402
from models.github_connection import GitHubConnection  # noqa: E402
from services import github_service  # noqa: E402

FRONTEND_ORIGIN = "http://localhost:5173"
TEST_TOKEN = "ghp_unit_test_access_token_1234567890"


@pytest.fixture(autouse=True)
def clean_db():
    Base.metadata.drop_all(bind=engine)
    init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(
        app,
        client=("127.0.0.1", 54321),
        base_url="http://localhost",
    ) as test_client:
        yield test_client


@pytest.fixture()
def encryption_key(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("GITHUB_TOKEN_ENCRYPTION_KEY", key)
    return key


def _connect_test_account(encryption_key: str, username: str = "codemind-test") -> None:
    with SessionLocal() as db:
        github_service.save_connection(db, username, TEST_TOKEN)


def _zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return stream.getvalue()


def _preview_submission(
    client: TestClient, project_name: str = "demo"
) -> tuple[int, str]:
    saved = client.post(
        "/api/code/save",
        json={
            "language": "python",
            "filename": "main.py",
            "code": "print('safe')\n",
        },
    )
    assert saved.status_code == 200
    submission_id = saved.json()["id"]
    response = client.post(
        "/api/github/preview",
        data={"project_name": project_name, "submission_id": str(submission_id)},
        headers={"Origin": FRONTEND_ORIGIN},
    )
    assert response.status_code == 200
    return submission_id, response.json()["preview_hash"]


def test_oauth_state_is_bound_to_http_only_cookie(client, monkeypatch, encryption_key):
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_ID", "client-id")
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv(
        "GITHUB_OAUTH_CALLBACK_URL",
        "http://localhost:8001/api/github/oauth/callback",
    )

    start = client.get("/api/github/oauth/start", follow_redirects=False)
    assert start.status_code == 302
    assert start.headers["set-cookie"].lower().find("httponly") >= 0
    state_cookie = client.cookies.get("codemind_github_oauth_state")
    assert state_cookie
    query = parse_qs(urlparse(start.headers["location"]).query)
    assert query["state"] == [state_cookie]
    assert "repo" in query["scope"]
    assert TEST_TOKEN not in start.headers["location"]

    with patch("services.github_service.exchange_oauth_code") as exchange:
        mismatch = client.get(
            "/api/github/oauth/callback",
            params={"code": "oauth-code", "state": "not-the-cookie-state"},
            follow_redirects=False,
        )

    assert mismatch.status_code == 303
    assert "github=state_error" in mismatch.headers["location"]
    exchange.assert_not_called()
    with SessionLocal() as db:
        assert db.get(GitHubConnection, 1) is None


def test_oauth_start_rejects_mismatched_callback_hostname(client, monkeypatch, encryption_key):
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_ID", "client-id")
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv(
        "GITHUB_OAUTH_CALLBACK_URL",
        "http://127.0.0.1:8001/api/github/oauth/callback",
    )
    response = client.get("/api/github/oauth/start")
    assert response.status_code == 503
    assert "same local hostname" in response.json()["detail"]


def test_oauth_stores_only_encrypted_token_and_status_never_returns_it(
    client, monkeypatch, encryption_key
):
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_ID", "client-id")
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv(
        "GITHUB_OAUTH_CALLBACK_URL",
        "http://localhost:8001/api/github/oauth/callback",
    )
    start = client.get("/api/github/oauth/start", follow_redirects=False)
    state = client.cookies.get("codemind_github_oauth_state")

    with patch(
        "services.github_service.exchange_oauth_code",
        return_value=("codemind-test", TEST_TOKEN),
    ) as exchange:
        callback = client.get(
            "/api/github/oauth/callback",
            params={"code": "temporary-code", "state": state},
            follow_redirects=False,
        )

    assert callback.status_code == 303
    assert "github=connected" in callback.headers["location"]
    exchange.assert_called_once_with("temporary-code")
    with SessionLocal() as db:
        connection = db.get(GitHubConnection, 1)
        assert connection is not None
        assert connection.username == "codemind-test"
        assert TEST_TOKEN not in connection.encrypted_access_token
        assert github_service.decrypt_access_token(connection.encrypted_access_token) == TEST_TOKEN

    status = client.get("/api/github/status")
    assert status.status_code == 200
    assert status.json()["connected"] is True
    assert status.json()["username"] == "codemind-test"
    assert TEST_TOKEN not in status.text


def test_github_routes_reject_non_loopback_clients(encryption_key):
    with TestClient(
        app,
        client=("192.0.2.10", 54321),
        base_url="http://localhost",
    ) as remote_client:
        response = remote_client.get("/api/github/status")
    assert response.status_code == 403


def test_repository_creation_requires_confirmation_and_uses_github_api(
    client, encryption_key
):
    _connect_test_account(encryption_key)
    submission_id, preview_hash = _preview_submission(
        client, project_name="new-codemind-repo"
    )
    data = {
        "name": "new-codemind-repo",
        "description": "Test repository",
        "private": "true",
        "project_name": "new-codemind-repo",
        "preview_hash": preview_hash,
        "submission_id": str(submission_id),
        "confirmed": "false",
    }

    with patch("services.github_service.create_repository") as create_repository:
        refused = client.post(
            "/api/github/repositories",
            data=data,
            headers={"Origin": FRONTEND_ORIGIN},
        )
        assert refused.status_code == 400
        create_repository.assert_not_called()

        data["confirmed"] = "true"
        with patch(
            "services.github_service.create_repository",
            return_value={
                "full_name": "codemind-test/new-codemind-repo",
                "name": "new-codemind-repo",
                "html_url": "https://github.com/codemind-test/new-codemind-repo",
                "default_branch": "main",
            },
        ) as create_repository:
            response = client.post(
                "/api/github/repositories",
                data=data,
                headers={"Origin": FRONTEND_ORIGIN},
            )

    assert response.status_code == 200
    assert response.json()["html_url"] == "https://github.com/codemind-test/new-codemind-repo"
    assert TEST_TOKEN not in response.text
    create_repository.assert_called_once_with(TEST_TOKEN, "new-codemind-repo", True, "Test repository")


def test_create_repository_sends_visibility_and_auto_init_to_github():
    class FakeResponse:
        is_error = False

        def json(self):
            return {
                "full_name": "codemind-test/private-demo",
                "name": "private-demo",
                "html_url": "https://github.com/codemind-test/private-demo",
                "default_branch": "main",
            }

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.call = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            self.call = (url, kwargs)
            return FakeResponse()

    fake_client = FakeClient()
    with patch("services.github_service.httpx.Client", return_value=fake_client):
        repository = github_service.create_repository(
            TEST_TOKEN, "private-demo", True, "Private demo"
        )

    url, call = fake_client.call
    assert url == "https://api.github.com/user/repos"
    assert call["headers"]["Authorization"] == f"Bearer {TEST_TOKEN}"
    assert call["json"] == {
        "name": "private-demo",
        "description": "Private demo",
        "private": True,
        "auto_init": True,
    }
    assert repository["default_branch"] == "main"


def test_publish_endpoint_requires_confirmation_and_publishes_reviewed_manifest(
    client, encryption_key
):
    _connect_test_account(encryption_key)
    submission_id, preview_hash = _preview_submission(client)
    endpoint = "/api/github/repositories/new-codemind-repo/publish"
    data = {
        "project_name": "demo",
        "submission_id": str(submission_id),
        "preview_hash": preview_hash,
        "confirmed": "false",
    }

    with patch("services.github_service.publish_bundle") as publish_bundle:
        refused = client.post(
            endpoint,
            data=data,
            headers={"Origin": FRONTEND_ORIGIN},
        )
        assert refused.status_code == 400
        publish_bundle.assert_not_called()

        data["confirmed"] = "true"
        with patch(
            "services.github_service.publish_bundle",
            return_value="https://github.com/codemind-test/new-codemind-repo/commit/abc123",
        ) as publish_bundle:
            response = client.post(
                endpoint,
                data=data,
                headers={"Origin": FRONTEND_ORIGIN},
            )

    assert response.status_code == 200
    assert response.json()["preview_hash"] == preview_hash
    assert response.json()["published_file_count"] == 3
    assert TEST_TOKEN not in response.text
    args = publish_bundle.call_args
    assert args.args[0] == TEST_TOKEN
    assert args.kwargs["owner"] == "codemind-test"
    assert args.kwargs["repository"] == "new-codemind-repo"


def test_publish_rejects_source_changed_since_preview(client, encryption_key):
    _connect_test_account(encryption_key)
    submission_id, preview_hash = _preview_submission(client)
    with SessionLocal() as db:
        row = db.get(__import__("models.submission", fromlist=["Submission"]).Submission, submission_id)
        row.original_code = "print('changed')\n"
        db.commit()

    response = client.post(
        "/api/github/repositories/new-codemind-repo/publish",
        data={
            "project_name": "demo",
            "submission_id": str(submission_id),
            "preview_hash": preview_hash,
            "confirmed": "true",
        },
        headers={"Origin": FRONTEND_ORIGIN},
    )
    assert response.status_code == 409


def test_zip_preview_excludes_secrets_unsafe_paths_and_generated_directories(
    client, encryption_key
):
    _connect_test_account(encryption_key)
    archive = _zip_bytes(
        {
            "src/main.py": "print('safe')\n",
            ".env": "GITHUB_TOKEN=do-not-publish-this\n",
            "src/service.py": 'api_key = "this-is-a-real-looking-secret-value"\n',
            "node_modules/pkg/index.js": "module.exports = 1;\n",
            "venv/Lib/site-packages/pkg.py": "print('skip')\n",
            "../escape.py": "print('unsafe')\n",
            "C:/escape.py": "print('unsafe')\n",
            "folder/CON.txt": "print('unsafe')\n",
            "folder/file?.py": "print('unsafe')\n",
            "README.txt": "Project notes.\n",
        }
    )

    response = client.post(
        "/api/github/preview",
        data={"project_name": "safe-demo"},
        files={"file": ("project.zip", archive, "application/zip")},
        headers={"Origin": FRONTEND_ORIGIN},
    )

    assert response.status_code == 200
    body = response.json()
    included = {item["path"] for item in body["files"]}
    skipped = {item["path"] for item in body["skipped_files"]}
    assert included == {"src/main.py", "README.txt", "README.md", ".gitignore"}
    assert {
        ".env",
        "src/service.py",
        "node_modules/pkg/index.js",
        "venv/Lib/site-packages/pkg.py",
        "../escape.py",
        "C:/escape.py",
        "folder/CON.txt",
        "folder/file?.py",
    } <= skipped
    assert "GITHUB_TOKEN" not in response.text


def test_zip_limits_and_symlink_paths_are_enforced(monkeypatch):
    monkeypatch.setattr(github_service, "MAX_ARCHIVE_BYTES", 10)
    with pytest.raises(HTTPException) as too_large:
        github_service._read_zip(b"x" * 11)
    assert too_large.value.status_code == 413

    monkeypatch.setattr(github_service, "MAX_ARCHIVE_BYTES", 1024 * 1024)
    monkeypatch.setattr(github_service, "MAX_FILE_COUNT", 1)
    with pytest.raises(HTTPException) as too_many:
        github_service._read_zip(_zip_bytes({"one.txt": "1", "two.txt": "2"}))
    assert too_many.value.status_code == 413

    monkeypatch.setattr(github_service, "MAX_FILE_COUNT", 10)
    monkeypatch.setattr(github_service, "MAX_EXPANDED_BYTES", 4)
    with pytest.raises(HTTPException) as expanded:
        github_service._read_zip(_zip_bytes({"large.txt": "12345"}))
    assert expanded.value.status_code == 413

    monkeypatch.setattr(github_service, "MAX_EXPANDED_BYTES", 1024)
    monkeypatch.setattr(github_service, "MAX_FILE_BYTES", 4)
    files, skipped = github_service._read_zip(_zip_bytes({"large.txt": "12345"}))
    assert not files
    assert skipped[0]["reason"] == "File exceeds the per-file size limit"

    monkeypatch.setattr(github_service, "MAX_FILE_BYTES", 1024)
    symlink_stream = io.BytesIO()
    with zipfile.ZipFile(symlink_stream, "w") as archive:
        symlink = zipfile.ZipInfo("linked.py")
        symlink.create_system = 3
        symlink.external_attr = (0o120777 << 16)
        archive.writestr(symlink, "target.py")
    files, skipped = github_service._read_zip(symlink_stream.getvalue())
    assert not files
    assert skipped[0]["reason"] == "Symbolic links are not published"


def test_zip_actual_expansion_limit_is_not_based_only_on_metadata(monkeypatch):
    class FakeMember:
        filename = "payload.txt"
        file_size = 0
        external_attr = 0

        def is_dir(self):
            return False

    class FakeArchive:
        def __init__(self, _):
            self.member = FakeMember()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def infolist(self):
            return [self.member]

        def open(self, _member):
            return io.BytesIO(b"12345")

    monkeypatch.setattr(github_service, "ZipFile", FakeArchive)
    monkeypatch.setattr(github_service, "MAX_ARCHIVE_BYTES", 1024)
    monkeypatch.setattr(github_service, "MAX_EXPANDED_BYTES", 4)
    monkeypatch.setattr(github_service, "MAX_FILE_BYTES", 10)

    with pytest.raises(HTTPException) as expanded:
        github_service._read_zip(b"fake-zip")
    assert expanded.value.status_code == 413


def test_git_tree_publish_uses_one_reviewed_commit():
    bundle = github_service.build_bundle(
        project_name="publish-demo",
        raw_zip=_zip_bytes({"main.py": "print('published')\n"}),
    )

    class FakeResponse:
        is_error = False

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    class FakeClient:
        def __init__(self, **kwargs):
            self.posts = []
            self.patches = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            if url.endswith("/git/ref/heads/main"):
                return FakeResponse({"object": {"sha": "parent-sha"}})
            if url.endswith("/git/commits/parent-sha"):
                return FakeResponse({"tree": {"sha": "base-tree"}})
            return FakeResponse({"full_name": "codemind-test/publish-demo", "default_branch": "main"})

        def post(self, url, **kwargs):
            self.posts.append((url, kwargs))
            if url.endswith("/git/blobs"):
                assert kwargs["json"]["encoding"] == "base64"
                base64.b64decode(kwargs["json"]["content"])
                return FakeResponse({"sha": f"blob-{len(self.posts)}"})
            if url.endswith("/git/trees"):
                return FakeResponse({"sha": "new-tree"})
            if url.endswith("/git/commits"):
                return FakeResponse({"sha": "new-commit"})
            raise AssertionError(f"Unexpected GitHub POST URL: {url}")

        def patch(self, url, **kwargs):
            self.patches.append((url, kwargs))
            return FakeResponse({"ref": "refs/heads/main"})

    fake_client = FakeClient()
    with patch("services.github_service.httpx.Client", return_value=fake_client):
        commit_url = github_service.publish_bundle(
            TEST_TOKEN,
            owner="codemind-test",
            repository="publish-demo",
            bundle=bundle,
        )

    assert commit_url == "https://github.com/codemind-test/publish-demo/commit/new-commit"
    tree_call = next(call for url, call in fake_client.posts if url.endswith("/git/trees"))
    assert tree_call["json"]["base_tree"] == "base-tree"
    assert len(tree_call["json"]["tree"]) == len(bundle.files)
    assert fake_client.patches[0][1]["json"] == {"sha": "new-commit", "force": False}
