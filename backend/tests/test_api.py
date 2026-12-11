"""Comprehensive backend test suite for CodeMind AI."""

from __future__ import annotations

import json
import os
import sys
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from database import Base, engine, init_db  # noqa: E402
from main import app  # noqa: E402
from services import ai_service  # noqa: E402


@pytest.fixture(autouse=True)
def clean_db():
    Base.metadata.drop_all(bind=engine)
    init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def test_health_endpoints(client: TestClient):
    r1 = client.get("/")
    assert r1.status_code == 200
    assert r1.json()["message"] == "Welcome to CodeMind AI!"

    r2 = client.get("/api/health")
    assert r2.status_code == 200
    data = r2.json()
    assert data["status"] == "healthy"
    assert data["database"]["ready"] is True
    assert "compilers" in data["execution"]


def test_validation_empty_and_invalid_language(client: TestClient):
    r_empty = client.post("/api/code/analyze", json={"language": "python", "code": "   "})
    assert r_empty.status_code == 422

    r_lang = client.post("/api/code/analyze", json={"language": "ruby", "code": "puts 1"})
    assert r_lang.status_code == 422


def test_code_quality_individual_separates_static_and_ai(client: TestClient):
    response = client.post(
        "/api/code-quality/analyze",
        json={
            "language": "python",
            "code": "print(undefined_quality_variable)\n",
            "filename": "quality.py",
            "save_submission": False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["filename"] == "quality.py"
    assert body["language"] == "python"
    assert body["status"] == "issues_detected"
    assert body["error_count"] >= 1
    assert len(body["static_diagnostics"]) >= 1
    assert all(item["source"] != "gemini-ai" for item in body["static_diagnostics"])
    assert len(body["diagnostics"]) >= len(body["static_diagnostics"])


def test_code_quality_project_zip_supported_skipped_and_aggregate(client: TestClient):
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("src/main.py", "print(undefined_project_name)\n")
        archive.writestr("src/clean.py", "print('clean')\n")
        archive.writestr("README.txt", "not source code")
        archive.writestr("src/empty.c", "")

    response = client.post(
        "/api/code-quality/analyze-project",
        files={"file": ("sample.zip", zip_buffer.getvalue(), "application/zip")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["project_filename"] == "sample.zip"
    assert body["analyzed_file_count"] == 2
    assert body["skipped_file_count"] == 1
    assert body["total_static_errors"] >= 1
    assert {item["filename"] for item in body["files"]} == {
        "src/main.py",
        "src/clean.py",
    }
    assert body["skipped_files"][0]["path"] == "src/empty.c"


def test_code_quality_project_rejects_non_zip(client: TestClient):
    response = client.post(
        "/api/code-quality/analyze-project",
        files={"file": ("project.txt", b"not a zip", "text/plain")},
    )
    assert response.status_code == 400


def test_file_upload_validation(client: TestClient):
    r_bad_ext = client.post(
        "/api/code/upload",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert r_bad_ext.status_code == 400

    r_empty = client.post(
        "/api/code/upload",
        files={"file": ("test.py", b"   ", "text/plain")},
    )
    assert r_empty.status_code == 400

    r_ok = client.post(
        "/api/code/upload",
        files={"file": ("demo.py", b"print(42)\n", "text/plain")},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["language"] == "python"
    assert r_ok.json()["code"] == "print(42)\n"


def test_python_analysis_cases(client: TestClient):
    # 1. Syntax error
    r_syn = client.post(
        "/api/code/analyze",
        json={"language": "python", "code": 'print("Hello"'},
    )
    assert r_syn.status_code == 200
    syn_data = r_syn.json()
    assert syn_data["status"] == "issues_detected"
    assert syn_data["error_count"] >= 1
    assert any(d["category"] == "Syntax Error" and d["line"] == 1 for d in syn_data["diagnostics"])

    # 2. Undefined variable (Reference Error via pylint)
    r_ref = client.post(
        "/api/code/analyze",
        json={"language": "python", "code": "print(undefined_variable_xyz)\n"},
    )
    assert r_ref.status_code == 200
    ref_data = r_ref.json()
    assert any(d["category"] == "Reference Error" for d in ref_data["diagnostics"])

    # 3. Literal division by zero
    r_div = client.post(
        "/api/code/analyze",
        json={"language": "python", "code": "print(10 / 0)\n"},
    )
    assert r_div.status_code == 200
    div_data = r_div.json()
    assert any(d["category"] == "Runtime Error" for d in div_data["diagnostics"])


def test_docker_unavailable_honest_error(client: TestClient):
    with patch.dict(os.environ, {"EXECUTION_MODE": "docker"}):
        with patch(
            "services.code_executor._check_docker_status",
            return_value={
                "docker_cli": True,
                "docker_running": False,
                "sandbox_image_ready": False,
                "detail": "Docker daemon is not running.",
            },
        ):
            r = client.post(
                "/api/code/execute",
                json={"language": "python", "code": "print(1 + 2)"},
            )
            assert r.status_code == 503
            body = r.json()
            assert body["status"] == "sandbox_unavailable"
            assert body["is_docker_isolated"] is False
            assert "Docker Desktop" in (body["setup_instructions"] or "")


def test_python_java_c_real_execution_and_errors(client: TestClient):
    with patch.dict(os.environ, {"EXECUTION_MODE": "local_subprocess", "EXECUTION_TIMEOUT_SECONDS": "3"}):
        # Python valid: a=10, b=20, print(a+b) -> 30
        r_py = client.post(
            "/api/code/execute",
            json={"language": "python", "code": "a = 10\nb = 20\nprint(a + b)\n"},
        )
        assert r_py.status_code == 200
        py_data = r_py.json()
        assert py_data["status"] == "success"
        assert py_data["stdout"].strip() == "30"
        assert py_data["exit_code"] == 0

        # Python ZeroDivisionError
        r_py_div = client.post(
            "/api/code/execute",
            json={"language": "python", "code": "print(10 / 0)\n"},
        )
        assert r_py_div.status_code == 200
        assert r_py_div.json()["status"] == "runtime_error"
        assert "ZeroDivisionError" in r_py_div.json()["stderr"]

        # Python TypeError
        r_py_type = client.post(
            "/api/code/execute",
            json={"language": "python", "code": 'print("age: " + 5)\n'},
        )
        assert r_py_type.status_code == 200
        assert r_py_type.json()["status"] == "runtime_error"
        assert "TypeError" in r_py_type.json()["stderr"]

        # Java valid Hello World
        java_ok = (
            "public class Main {\n"
            "    public static void main(String[] args) {\n"
            '        System.out.println("Hello World");\n'
            "    }\n"
            "}\n"
        )
        r_java = client.post(
            "/api/code/execute",
            json={"language": "java", "code": java_ok},
        )
        assert r_java.status_code == 200
        assert r_java.json()["status"] == "success"
        assert r_java.json()["stdout"].strip() == "Hello World"

        # Java invalid syntax
        java_bad = (
            "public class Main {\n"
            "    public static void main(String[] args) {\n"
            '        System.out.println("Hello")\n'
            "    }\n"
            "}\n"
        )
        r_java_bad = client.post(
            "/api/code/execute",
            json={"language": "java", "code": java_bad},
        )
        assert r_java_bad.status_code == 200
        assert r_java_bad.json()["status"] == "compilation_error"

        r_java_ana = client.post(
            "/api/code/analyze",
            json={"language": "java", "code": java_bad},
        )
        assert r_java_ana.status_code == 200
        assert r_java_ana.json()["error_count"] >= 1

        # C valid Hello World
        c_ok = (
            "#include <stdio.h>\n"
            "int main() {\n"
            '    printf("Hello World\\n");\n'
            "    return 0;\n"
            "}\n"
        )
        r_c = client.post(
            "/api/code/execute",
            json={"language": "c", "code": c_ok},
        )
        assert r_c.status_code == 200
        assert r_c.json()["status"] == "success"
        assert r_c.json()["stdout"].strip() == "Hello World"

        # C invalid syntax
        c_bad = (
            "#include <stdio.h>\n"
            "int main() {\n"
            '    printf("Broken")\n'
            "    return 0;\n"
            "}\n"
        )
        r_c_bad = client.post(
            "/api/code/execute",
            json={"language": "c", "code": c_bad},
        )
        assert r_c_bad.status_code == 200
        assert r_c_bad.json()["status"] == "compilation_error"

        r_c_ana = client.post(
            "/api/code/analyze",
            json={"language": "c", "code": c_bad},
        )
        assert r_c_ana.status_code == 200
        assert r_c_ana.json()["error_count"] >= 1

        # Execution timeout test (infinite loop)
        r_timeout = client.post(
            "/api/code/execute",
            json={"language": "python", "code": "while True:\n    pass\n"},
        )
        assert r_timeout.status_code == 200
        t_data = r_timeout.json()
        assert t_data["status"] == "timeout"
        assert t_data["timed_out"] is True


def test_missing_compiler_handling(client: TestClient):
    with patch.dict(os.environ, {"EXECUTION_MODE": "local_subprocess"}):
        with patch("services.code_executor.shutil.which", return_value=None):
            r = client.post(
                "/api/code/execute",
                json={"language": "c", "code": "#include <stdio.h>\nint main(){return 0;}"},
            )
            assert r.status_code == 503
            assert r.json()["status"] == "compiler_missing"


def test_gemini_client_uses_bounded_http_timeout():
    fake_client = SimpleNamespace()

    with patch.dict(os.environ, {"GEMINI_API_KEY": "test_key_valid_length_123456"}):
        with patch("services.ai_service.genai.Client", return_value=fake_client) as client_factory:
            result = ai_service._get_client()

    assert result is fake_client
    kwargs = client_factory.call_args.kwargs
    assert kwargs["api_key"] == "test_key_valid_length_123456"
    assert kwargs["http_options"].timeout == 15000


def test_gemini_timeout_falls_back_to_static_analysis_gracefully():
    captured_configs = []

    class TimeoutModels:
        def generate_content(self, **kwargs):
            captured_configs.append(kwargs["config"])
            raise TimeoutError("Gemini request timed out")

    fake_client = SimpleNamespace(models=TimeoutModels())

    with patch.dict(
        os.environ,
        {
            "GEMINI_API_KEY": "test_key_valid_length_123456",
            "GEMINI_MODEL": "gemini-3.5-flash",
        },
    ):
        with patch("services.ai_service._get_client", return_value=fake_client):
            result = ai_service.enrich_analysis_with_ai(
                language="python",
                code="print(1)\n",
                diagnostics=[],
                compiler_output="",
            )

    assert result["ai_status"] == "error"
    assert "timed out" in result["ai_message"].lower()
    assert result["summary"] is None
    assert result["issue_updates"] == {}
    assert result["logical_issues"] == []
    assert (
        captured_configs[0].thinking_config.thinking_level
        == ai_service.types.ThinkingLevel.MINIMAL
    )
    assert captured_configs[0].thinking_config.thinking_budget is None


def test_ai_unconfigured_and_failure_graceful(client: TestClient):
    with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
        r_corr = client.post(
            "/api/code/correct",
            json={"language": "python", "code": 'print("Hello"'},
        )
        assert r_corr.status_code == 200
        assert r_corr.json()["ai_status"] == "unconfigured"
        assert r_corr.json()["validation_status"] == "not_generated"

        r_chat = client.post(
            "/api/chat",
            json={
                "message": "Explain my current code.",
                "context": {"language": "python", "code": "print(1)"},
            },
        )
        assert r_chat.status_code == 200
        assert r_chat.json()["ai_status"] == "unconfigured"


def test_correction_validation_and_execution_flow(client: TestClient):
    captured_configs = []
    fake_payload = json.dumps(
        {
            "corrected_code": 'print("Hello")',
            "correction_explanation": "Added the missing closing parenthesis.",
            "changes_summary": ["Closed print() call on line 1"],
        }
    )

    class FakeModels:
        def generate_content(self, **kwargs):
            captured_configs.append(kwargs["config"])
            return SimpleNamespace(text=fake_payload)

    fake_client = SimpleNamespace(models=FakeModels())

    with patch.dict(
        os.environ,
        {
            "GEMINI_API_KEY": "test_key_valid_length_123456",
            "GEMINI_MODEL": "gemini-3.5-flash",
            "EXECUTION_MODE": "local_subprocess",
        },
    ):
        with patch("services.ai_service._get_client", return_value=fake_client):
            r_corr = client.post(
                "/api/code/correct",
                json={"language": "python", "code": 'print("Hello"'},
            )
            assert r_corr.status_code == 200
            corr_data = r_corr.json()
            assert corr_data["ai_status"] == "success"
            assert corr_data["validation_status"] == "valid"
            assert corr_data["is_executable"] is True
            assert corr_data["corrected_code"] == 'print("Hello")'
            assert corr_data["original_code"] == 'print("Hello"'
            assert (
                captured_configs[0].thinking_config.thinking_level
                == ai_service.types.ThinkingLevel.MINIMAL
            )
            assert captured_configs[0].thinking_config.thinking_budget is None

            # Execute the validated corrected code
            r_exec = client.post(
                "/api/code/execute",
                json={
                    "language": "python",
                    "code": corr_data["corrected_code"],
                    "submission_id": corr_data["submission_id"],
                    "is_corrected_code": True,
                },
            )
            assert r_exec.status_code == 200
            assert r_exec.json()["stdout"].strip() == "Hello"


def test_chatbot_receives_code_context(client: TestClient):
    captured_contents = {}

    class FakeModels:
        def generate_content(self, **kwargs):
            captured_contents["contents"] = kwargs.get("contents")
            return SimpleNamespace(text="Your code sets `x = 5` and prints `x * 2`, which outputs `10`.")

    fake_client = SimpleNamespace(models=FakeModels())

    with patch.dict(os.environ, {"GEMINI_API_KEY": "test_key_valid_length_123456"}):
        with patch("services.ai_service._get_client", return_value=fake_client):
            r_chat = client.post(
                "/api/chat",
                json={
                    "message": "Explain my current code.",
                    "context": {
                        "language": "python",
                        "code": "x = 5\nprint(x * 2)",
                        "diagnostics": [],
                        "execution_output": {"status": "success", "stdout": "10\n"},
                    },
                },
            )
            assert r_chat.status_code == 200
            body = r_chat.json()
            assert body["ai_status"] == "success"
            assert body["context_attached"]["has_code"] is True
            serialized_ctx = str(captured_contents["contents"])
            assert "x = 5" in serialized_ctx
            assert "Explain my current code." in serialized_ctx


def test_history_and_reports_persistence(client: TestClient):
    with patch.dict(os.environ, {"EXECUTION_MODE": "local_subprocess"}):
        r1 = client.post(
            "/api/code/execute",
            json={"language": "python", "code": "print(7 * 6)\n", "filename": "calc.py"},
        )
        assert r1.status_code == 200
        sub_id = r1.json()["submission_id"]
        assert isinstance(sub_id, int)

        r_hist = client.get("/api/history?q=calc")
        assert r_hist.status_code == 200
        assert r_hist.json()["total"] == 1
        assert r_hist.json()["items"][0]["id"] == sub_id

        r_rep = client.get("/api/reports/summary")
        assert r_rep.status_code == 200
        rep = r_rep.json()
        assert rep["total_submissions"] == 1
        assert rep["language_counts"]["python"] == 1
        assert rep["successful_executions"] == 1

        r_del = client.delete(f"/api/history/{sub_id}")
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True

        r_404 = client.get(f"/api/history/{sub_id}")
        assert r_404.status_code == 404
