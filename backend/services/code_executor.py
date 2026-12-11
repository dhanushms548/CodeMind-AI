"""Isolated real program execution service for Python, Java, and C."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from config import settings
from utils.language_utils import (
    build_clean_subprocess_env,
    build_safe_filename,
    extract_java_class_name,
)

DOCKER_SETUP_INSTRUCTIONS = (
    "Docker isolated execution is enabled (EXECUTION_MODE=docker), but the Docker daemon "
    "or sandbox image is not ready.\n\n"
    "Windows Setup Instructions:\n"
    "1. Launch Docker Desktop and wait until the Linux container engine is running.\n"
    "2. Verify Docker with: docker info\n"
    "3. Build the CodeMind AI sandbox image from the project root:\n"
    "   docker build -t codemind-sandbox:latest -f backend/Dockerfile backend\n\n"
    "For local development without Docker Desktop, you may explicitly set "
    "EXECUTION_MODE=local_subprocess in backend/.env (note: local subprocess mode is NOT container-isolated)."
)


def _truncate_output(text: str) -> str:
    limit = settings.max_output_chars
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [output truncated at {limit} characters]"


def _check_docker_status() -> dict[str, Any]:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return {
            "docker_cli": False,
            "docker_running": False,
            "sandbox_image_ready": False,
            "detail": "Docker CLI not found on PATH.",
        }

    try:
        info_proc = subprocess.run(
            [docker_bin, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        if info_proc.returncode != 0:
            return {
                "docker_cli": True,
                "docker_running": False,
                "sandbox_image_ready": False,
                "detail": (info_proc.stderr or info_proc.stdout or "Docker daemon is not running.").strip(),
            }

        img_proc = subprocess.run(
            [docker_bin, "image", "inspect", settings.docker_sandbox_image],
            capture_output=True,
            text=True,
            timeout=4,
        )
        image_ready = img_proc.returncode == 0
        return {
            "docker_cli": True,
            "docker_running": True,
            "sandbox_image_ready": image_ready,
            "docker_version": info_proc.stdout.strip(),
            "detail": (
                "Docker daemon and sandbox image are ready."
                if image_ready
                else f"Docker is running, but image '{settings.docker_sandbox_image}' is not built yet."
            ),
        }
    except Exception as exc:
        return {
            "docker_cli": True,
            "docker_running": False,
            "sandbox_image_ready": False,
            "detail": str(exc),
        }


def get_system_capabilities() -> dict[str, Any]:
    """Inspect real host compilers, Python runtime, and Docker sandbox availability."""
    docker_status = _check_docker_status()
    return {
        "execution_mode": settings.execution_mode,
        "docker": docker_status,
        "compilers": {
            "python": {
                "available": True,
                "path": sys.executable,
                "version": sys.version.split()[0],
            },
            "java": {
                "available": bool(shutil.which("javac") and shutil.which("java")),
                "javac_path": shutil.which("javac"),
                "java_path": shutil.which("java"),
            },
            "c": {
                "available": bool(shutil.which("gcc")),
                "gcc_path": shutil.which("gcc"),
            },
        },
    }


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
            )
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _run_subprocess_with_timeout(
    cmd: list[str],
    cwd: str,
    env: dict[str, str],
    stdin_data: str,
    timeout_seconds: int,
) -> tuple[int, str, str, bool, float]:
    """Run an isolated child process with strict timeout and clean process-tree termination."""
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    start = time.perf_counter()
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        shell=False,
        creationflags=creation_flags,
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(input=stdin_data, timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=3)
        except Exception:
            stdout, stderr = "", ""
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    return (
        proc.returncode if proc.returncode is not None else -1,
        _truncate_output(stdout or ""),
        _truncate_output(stderr or ""),
        timed_out,
        elapsed_ms,
    )


def _execute_in_docker(
    language: str, code: str, stdin_data: str
) -> dict[str, Any]:
    docker_status = _check_docker_status()
    if not (docker_status["docker_running"] and docker_status["sandbox_image_ready"]):
        return {
            "language": language,
            "status": "sandbox_unavailable",
            "stdout": "",
            "stderr": docker_status["detail"],
            "compile_output": "",
            "exit_code": None,
            "execution_time_ms": None,
            "timed_out": False,
            "sandbox_mode": "docker",
            "is_docker_isolated": False,
            "security_notice": "Execution refused because Docker sandbox is unavailable.",
            "setup_instructions": DOCKER_SETUP_INSTRUCTIONS,
        }

    docker_bin = shutil.which("docker") or "docker"
    timeout = settings.execution_timeout_seconds
    filename = build_safe_filename(language, code)

    with tempfile.TemporaryDirectory(prefix="codemind_dkr_") as tmpdir:
        tmp_path = Path(tmpdir)
        src_path = tmp_path / filename
        src_path.write_text(code, encoding="utf-8")

        if language == "python":
            inner_cmd = ["python3", "-I", filename]
        elif language == "java":
            class_name = extract_java_class_name(code)
            inner_cmd = [
                "sh",
                "-c",
                f"javac -encoding UTF-8 {filename} && java -Xmx128m {class_name}",
            ]
        elif language == "c":
            inner_cmd = [
                "sh",
                "-c",
                f"gcc -O2 -Wall {filename} -o program && ./program",
            ]
        else:
            raise ValueError(f"Unsupported language: {language}")

        container_name = f"codemind_run_{uuid.uuid4().hex[:12]}"
        mount_src = str(tmp_path.resolve())
        docker_cmd = [
            docker_bin,
            "run",
            "--rm",
            "-i",
            "--name",
            container_name,
            "--network=none",
            f"--cpus={settings.docker_cpu_limit}",
            f"--memory={settings.docker_memory_limit}",
            f"--memory-swap={settings.docker_memory_limit}",
            f"--pids-limit={settings.docker_pids_limit}",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=64m",
            "-v",
            f"{mount_src}:/work:rw",
            "-w",
            "/work",
            "-e",
            "HOME=/work",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            settings.docker_sandbox_image,
            *inner_cmd,
        ]

        start = time.perf_counter()
        proc = subprocess.Popen(
            docker_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            shell=False,
        )
        timed_out = False
        try:
            stdout, stderr = proc.communicate(input=stdin_data, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            subprocess.run(
                [docker_bin, "kill", container_name],
                capture_output=True,
                timeout=5,
            )
            _kill_process_tree(proc)
            try:
                stdout, stderr = proc.communicate(timeout=3)
            except Exception:
                stdout, stderr = "", ""

        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        exit_code = proc.returncode if proc.returncode is not None else -1

        if timed_out:
            return {
                "language": language,
                "status": "timeout",
                "stdout": _truncate_output(stdout or ""),
                "stderr": f"Execution timed out after {timeout} seconds and container was terminated.",
                "compile_output": "",
                "exit_code": exit_code,
                "execution_time_ms": elapsed_ms,
                "timed_out": True,
                "sandbox_mode": "docker",
                "is_docker_isolated": True,
                "security_notice": "Executed inside isolated Docker container (--network=none, non-root, resource-capped).",
                "setup_instructions": None,
            }

        status = "success" if exit_code == 0 else "runtime_error"
        return {
            "language": language,
            "status": status,
            "stdout": _truncate_output(stdout or ""),
            "stderr": _truncate_output(stderr or ""),
            "compile_output": "",
            "exit_code": exit_code,
            "execution_time_ms": elapsed_ms,
            "timed_out": False,
            "sandbox_mode": "docker",
            "is_docker_isolated": True,
            "security_notice": "Executed inside isolated Docker container (--network=none, non-root, resource-capped).",
            "setup_instructions": None,
        }


def _execute_in_local_subprocess(
    language: str, code: str, stdin_data: str
) -> dict[str, Any]:
    timeout = settings.execution_timeout_seconds
    filename = build_safe_filename(language, code)
    security_notice = (
        "Running in explicit local_subprocess dev mode (isolated temp dir & stripped environment, "
        "NOT container-isolated). Start Docker Desktop and set EXECUTION_MODE=docker for full isolation."
    )

    with tempfile.TemporaryDirectory(prefix="codemind_exec_") as tmpdir:
        tmp_path = Path(tmpdir)
        src_path = tmp_path / filename
        src_path.write_text(code, encoding="utf-8")
        clean_env = build_clean_subprocess_env(tmp_path)

        if language == "python":
            code_rc, stdout, stderr, timed_out, elapsed_ms = _run_subprocess_with_timeout(
                [sys.executable, "-I", str(src_path)],
                cwd=tmpdir,
                env=clean_env,
                stdin_data=stdin_data,
                timeout_seconds=timeout,
            )
            if timed_out:
                return {
                    "language": language,
                    "status": "timeout",
                    "stdout": stdout,
                    "stderr": f"Execution timed out after {timeout} seconds (possible infinite loop).",
                    "compile_output": "",
                    "exit_code": code_rc,
                    "execution_time_ms": elapsed_ms,
                    "timed_out": True,
                    "sandbox_mode": "local_subprocess",
                    "is_docker_isolated": False,
                    "security_notice": security_notice,
                    "setup_instructions": None,
                }
            return {
                "language": language,
                "status": "success" if code_rc == 0 else "runtime_error",
                "stdout": stdout,
                "stderr": stderr,
                "compile_output": "",
                "exit_code": code_rc,
                "execution_time_ms": elapsed_ms,
                "timed_out": False,
                "sandbox_mode": "local_subprocess",
                "is_docker_isolated": False,
                "security_notice": security_notice,
                "setup_instructions": None,
            }

        if language == "java":
            javac_bin = shutil.which("javac")
            java_bin = shutil.which("java")
            if not javac_bin or not java_bin:
                return {
                    "language": language,
                    "status": "compiler_missing",
                    "stdout": "",
                    "stderr": "JDK compiler (javac) or runtime (java) is not installed on PATH.",
                    "compile_output": "",
                    "exit_code": None,
                    "execution_time_ms": None,
                    "timed_out": False,
                    "sandbox_mode": "local_subprocess",
                    "is_docker_isolated": False,
                    "security_notice": security_notice,
                    "setup_instructions": (
                        "Install Eclipse Temurin JDK 17+ or Oracle JDK on Windows, add its bin directory "
                        "to PATH, and restart the backend."
                    ),
                }

            comp_rc, comp_out, comp_err, comp_to, comp_ms = _run_subprocess_with_timeout(
                [javac_bin, "-encoding", "UTF-8", str(src_path)],
                cwd=tmpdir,
                env=clean_env,
                stdin_data="",
                timeout_seconds=15,
            )
            compile_combined = "\n".join(p for p in [comp_out.strip(), comp_err.strip()] if p)
            if comp_to or comp_rc != 0:
                return {
                    "language": language,
                    "status": "compilation_error",
                    "stdout": "",
                    "stderr": compile_combined or "Java compilation failed.",
                    "compile_output": compile_combined,
                    "exit_code": comp_rc,
                    "execution_time_ms": comp_ms,
                    "timed_out": comp_to,
                    "sandbox_mode": "local_subprocess",
                    "is_docker_isolated": False,
                    "security_notice": security_notice,
                    "setup_instructions": None,
                }

            class_name = extract_java_class_name(code)
            run_rc, stdout, stderr, timed_out, run_ms = _run_subprocess_with_timeout(
                [java_bin, "-Xmx128m", "-cp", tmpdir, class_name],
                cwd=tmpdir,
                env=clean_env,
                stdin_data=stdin_data,
                timeout_seconds=timeout,
            )
            if timed_out:
                return {
                    "language": language,
                    "status": "timeout",
                    "stdout": stdout,
                    "stderr": f"Java program timed out after {timeout} seconds.",
                    "compile_output": compile_combined,
                    "exit_code": run_rc,
                    "execution_time_ms": run_ms,
                    "timed_out": True,
                    "sandbox_mode": "local_subprocess",
                    "is_docker_isolated": False,
                    "security_notice": security_notice,
                    "setup_instructions": None,
                }
            return {
                "language": language,
                "status": "success" if run_rc == 0 else "runtime_error",
                "stdout": stdout,
                "stderr": stderr,
                "compile_output": compile_combined,
                "exit_code": run_rc,
                "execution_time_ms": run_ms,
                "timed_out": False,
                "sandbox_mode": "local_subprocess",
                "is_docker_isolated": False,
                "security_notice": security_notice,
                "setup_instructions": None,
            }

        if language == "c":
            gcc_bin = shutil.which("gcc")
            if not gcc_bin:
                return {
                    "language": language,
                    "status": "compiler_missing",
                    "stdout": "",
                    "stderr": "GCC compiler (gcc) was not found on PATH.",
                    "compile_output": "",
                    "exit_code": None,
                    "execution_time_ms": None,
                    "timed_out": False,
                    "sandbox_mode": "local_subprocess",
                    "is_docker_isolated": False,
                    "security_notice": security_notice,
                    "setup_instructions": (
                        "Install MSYS2 / MinGW-w64 GCC on Windows (e.g., winget install MSYS2.MSYS2), "
                        "install mingw-w64-ucrt-x86_64-gcc, and add C:\\msys64\\ucrt64\\bin to PATH."
                    ),
                }

            exe_name = "program.exe" if os.name == "nt" else "program"
            exe_path = tmp_path / exe_name
            comp_rc, comp_out, comp_err, comp_to, comp_ms = _run_subprocess_with_timeout(
                [gcc_bin, "-O2", "-Wall", "-Wextra", str(src_path), "-o", str(exe_path)],
                cwd=tmpdir,
                env=clean_env,
                stdin_data="",
                timeout_seconds=15,
            )
            compile_combined = "\n".join(p for p in [comp_out.strip(), comp_err.strip()] if p)
            if comp_to or comp_rc != 0 or not exe_path.exists():
                return {
                    "language": language,
                    "status": "compilation_error",
                    "stdout": "",
                    "stderr": compile_combined or "C compilation failed.",
                    "compile_output": compile_combined,
                    "exit_code": comp_rc,
                    "execution_time_ms": comp_ms,
                    "timed_out": comp_to,
                    "sandbox_mode": "local_subprocess",
                    "is_docker_isolated": False,
                    "security_notice": security_notice,
                    "setup_instructions": None,
                }

            run_rc, stdout, stderr, timed_out, run_ms = _run_subprocess_with_timeout(
                [str(exe_path)],
                cwd=tmpdir,
                env=clean_env,
                stdin_data=stdin_data,
                timeout_seconds=timeout,
            )
            if timed_out:
                return {
                    "language": language,
                    "status": "timeout",
                    "stdout": stdout,
                    "stderr": f"C program timed out after {timeout} seconds.",
                    "compile_output": compile_combined,
                    "exit_code": run_rc,
                    "execution_time_ms": run_ms,
                    "timed_out": True,
                    "sandbox_mode": "local_subprocess",
                    "is_docker_isolated": False,
                    "security_notice": security_notice,
                    "setup_instructions": None,
                }
            return {
                "language": language,
                "status": "success" if run_rc == 0 else "runtime_error",
                "stdout": stdout,
                "stderr": stderr,
                "compile_output": compile_combined,
                "exit_code": run_rc,
                "execution_time_ms": run_ms,
                "timed_out": False,
                "sandbox_mode": "local_subprocess",
                "is_docker_isolated": False,
                "security_notice": security_notice,
                "setup_instructions": None,
            }

        raise ValueError(f"Unsupported language: {language}")


def execute_code(language: str, code: str, stdin_data: str = "") -> dict[str, Any]:
    """Execute code in the configured isolated runtime (Docker by default)."""
    if settings.execution_mode == "local_subprocess":
        return _execute_in_local_subprocess(language, code, stdin_data)
    return _execute_in_docker(language, code, stdin_data)
